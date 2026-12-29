import sqlite3
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime

import pytest

import database as db
from database import ModelResult, Stage
from eligibility import Branches, Criteria, Flag, Profile

ME = Profile(
    cgpa=6.8,
    branches=("CSE", "Computer Science"),
    graduation_year=2028,
    active_backlogs=0,
)
FULL = Criteria(
    min_cgpa=6.5,
    branches=frozenset({"CSE", "IT"}),
    graduation_years=frozenset({2027, 2028}),
    max_active_backlogs=2,
    min_class_10=60,
    min_class_12=65.5,
    other_requirements=("No gap year, ever", "Age below 25"),
)
NOTHING_SAID = Criteria()
ZEROS = Criteria(min_cgpa=0, max_active_backlogs=0, min_class_10=0, min_class_12=0)


@pytest.fixture
def path(tmp_path):
    """A throwaway database file, so tests never touch my real data."""
    return tmp_path / "test.db"


@pytest.fixture
def conn(path):
    with closing(db.connect(path)) as conn:
        yield conn


def add(conn, criteria=FULL, deadline=None, company="Acme"):
    return db.add_opportunity(conn, company, "Intern", "Notice text", criteria, deadline)


def count(conn, table):
    return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]


# Profile


def test_no_profile_until_one_is_saved(conn):
    assert db.load_profile(conn) is None


def test_profile_survives_closing_the_file(path):
    with closing(db.connect(path)) as conn:
        db.save_profile(conn, ME)
    with closing(db.connect(path)) as conn:
        assert db.load_profile(conn) == ME


def test_saving_the_profile_again_replaces_it(conn):
    db.save_profile(conn, ME)
    changed = Profile(7.1, ("IT",), 2027, 1)
    db.save_profile(conn, changed)
    assert db.load_profile(conn) == changed
    assert count(conn, "profile") == 1


# Opportunities and notice versions


@pytest.mark.parametrize("criteria", [FULL, NOTHING_SAID, ZEROS])
def test_criteria_survive_closing_the_file(path, criteria):
    with closing(db.connect(path)) as conn:
        opportunity_id = add(conn, criteria)
    with closing(db.connect(path)) as conn:
        [version] = db.list_versions(conn, opportunity_id)
    assert version.criteria == criteria


def test_none_and_zero_stay_different(conn):
    [nothing] = db.list_versions(conn, add(conn, NOTHING_SAID))
    [zeros] = db.list_versions(conn, add(conn, ZEROS))
    assert nothing.criteria.min_cgpa is None
    assert nothing.criteria.max_active_backlogs is None
    assert zeros.criteria.min_cgpa is not None and zeros.criteria.min_cgpa == 0
    assert zeros.criteria.max_active_backlogs is not None
    assert zeros.criteria.max_active_backlogs == 0


def test_new_opportunity_starts_as_saved_with_version_1(conn):
    opportunity = db.get_opportunity(conn, add(conn, deadline=date(2027, 1, 15)))
    assert (opportunity.company, opportunity.role) == ("Acme", "Intern")
    assert opportunity.stage is Stage.SAVED
    assert opportunity.latest.version == 1
    assert opportunity.latest.original_text == "Notice text"
    assert opportunity.latest.deadline == date(2027, 1, 15)


def test_unknown_opportunity_is_none(conn):
    assert db.get_opportunity(conn, 999) is None


def test_failed_version_1_does_not_leave_an_opportunity_behind(conn):
    with pytest.raises(sqlite3.IntegrityError):
        db.add_opportunity(conn, "Acme", "Intern", None, FULL, None)
    assert count(conn, "opportunity") == 0


def test_revision_is_added_and_the_old_version_is_unchanged(conn):
    opportunity_id = add(conn, FULL, date(2027, 1, 15))
    [before] = db.list_versions(conn, opportunity_id)

    db.add_version(conn, opportunity_id, "Revised", ZEROS, date(2027, 2, 1))

    first, second = db.list_versions(conn, opportunity_id)
    assert first == before
    assert (second.version, second.original_text) == (2, "Revised")
    assert db.get_opportunity(conn, opportunity_id).latest == second


def test_version_numbers_are_separate_for_each_opportunity(conn):
    first, second = add(conn), add(conn)
    db.add_version(conn, first, "Revised", FULL, None)
    db.add_version(conn, second, "Revised", FULL, None)
    assert [v.version for v in db.list_versions(conn, second)] == [1, 2]


def test_foreign_keys_reject_a_version_without_an_opportunity(conn):
    with pytest.raises(sqlite3.IntegrityError, match="FOREIGN KEY"):
        db.add_version(conn, 999, "Text", FULL, None)


def test_list_is_sorted_by_latest_deadline_with_no_deadline_last(conn):
    add(conn, company="None", deadline=None)
    add(conn, company="March", deadline=date(2027, 3, 1))
    moved = add(conn, company="Moved", deadline=date(2027, 1, 1))
    add(conn, company="February", deadline=date(2027, 2, 1))
    db.add_version(conn, moved, "Extended", FULL, date(2027, 4, 1))

    companies = [o.company for o in db.list_opportunities(conn)]
    assert companies == ["February", "March", "Moved", "None"]


# Stages


def test_stage_change_is_saved_with_its_date(conn):
    opportunity_id = add(conn)
    before = datetime.now().replace(microsecond=0)
    db.change_stage(conn, opportunity_id, Stage.APPLIED)
    db.change_stage(conn, opportunity_id, Stage.TEST)

    assert db.get_opportunity(conn, opportunity_id).stage is Stage.TEST
    first, second = db.list_stage_changes(conn, opportunity_id)
    assert (first.old, first.new) == (Stage.SAVED, Stage.APPLIED)
    assert (second.old, second.new) == (Stage.APPLIED, Stage.TEST)
    assert before <= first.changed_at <= datetime.now()


def test_choosing_the_current_stage_records_nothing(conn):
    opportunity_id = add(conn)
    db.change_stage(conn, opportunity_id, Stage.SAVED)
    assert db.list_stage_changes(conn, opportunity_id) == []


def test_stage_is_not_changed_if_the_history_cannot_be_saved(conn):
    opportunity_id = add(conn)
    conn.execute(
        "CREATE TRIGGER broken BEFORE INSERT ON stage_change "
        "BEGIN SELECT RAISE(ABORT, 'history failed'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="history failed"):
        db.change_stage(conn, opportunity_id, Stage.APPLIED)
    assert db.get_opportunity(conn, opportunity_id).stage is Stage.SAVED


def test_changing_the_stage_of_an_unknown_opportunity_is_an_error(conn):
    with pytest.raises(LookupError):
        db.change_stage(conn, 999, Stage.APPLIED)


# Editing, deleting and backups


def test_company_and_role_can_be_corrected(conn):
    opportunity_id = add(conn)
    db.rename_opportunity(conn, opportunity_id, "Acme Ltd", "Trainee")
    saved = db.get_opportunity(conn, opportunity_id)
    assert (saved.company, saved.role) == ("Acme Ltd", "Trainee")


def test_delete_removes_one_opportunity_with_its_versions_and_history(conn):
    gone, kept = add(conn), add(conn)
    db.add_version(conn, gone, "Revised", FULL, None)
    for opportunity_id in (gone, kept):
        db.change_stage(conn, opportunity_id, Stage.APPLIED)

    db.delete_opportunity(conn, gone)

    assert [o.id for o in db.list_opportunities(conn)] == [kept]
    assert count(conn, "notice_version") == 1
    assert count(conn, "stage_change") == 1


def test_failed_delete_removes_nothing(conn):
    opportunity_id = add(conn)
    db.change_stage(conn, opportunity_id, Stage.APPLIED)
    conn.execute(
        "CREATE TRIGGER broken BEFORE DELETE ON opportunity "
        "BEGIN SELECT RAISE(ABORT, 'delete failed'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="delete failed"):
        db.delete_opportunity(conn, opportunity_id)
    assert len(db.list_versions(conn, opportunity_id)) == 1
    assert len(db.list_stage_changes(conn, opportunity_id)) == 1


# Pay and skills, added in phase 2


def test_pay_and_skills_are_saved_with_each_version(conn):
    opportunity_id = db.add_opportunity(
        conn, "Acme", "Intern", "Text", FULL, None, "Rs 20,000", ("SQL", "Python")
    )
    db.add_version(conn, opportunity_id, "Revised", FULL, None)
    first, second = db.list_versions(conn, opportunity_id)
    assert (first.pay, first.skills) == ("Rs 20,000", ("SQL", "Python"))
    assert (second.pay, second.skills) == (None, None)


def test_a_phase_1_database_is_upgraded_without_losing_anything(path):
    with closing(sqlite3.connect(path)) as old, old:
        old.executescript(PHASE_1_TABLES)
    for _ in range(2):  # opening it again must not upgrade it twice
        with closing(db.connect(path)) as conn:
            [version] = db.list_versions(conn, 1)
            assert version.original_text == "Old text"
            assert version.criteria == Criteria(min_cgpa=0, max_active_backlogs=None)
            assert version.deadline == date(2027, 1, 15)
            assert (version.pay, version.skills) == (None, None)
            assert db.get_opportunity(conn, 1).stage is Stage.APPLIED
            assert db.load_profile(conn) == Profile(7.5, ("CSE",), 2028, 0, None, None)


# What database.py created before pay and skills existed.
PHASE_1_TABLES = """
CREATE TABLE opportunity (
    id INTEGER PRIMARY KEY, company TEXT NOT NULL, role TEXT NOT NULL,
    stage TEXT NOT NULL
);
CREATE TABLE notice_version (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunity (id),
    version INTEGER NOT NULL, original_text TEXT NOT NULL, min_cgpa REAL,
    branches TEXT, graduation_years TEXT, max_active_backlogs INTEGER,
    deadline TEXT, created_at TEXT NOT NULL, UNIQUE (opportunity_id, version)
);
CREATE TABLE profile (
    id INTEGER PRIMARY KEY CHECK (id = 1), cgpa REAL NOT NULL,
    branches TEXT NOT NULL, graduation_year INTEGER NOT NULL,
    active_backlogs INTEGER NOT NULL
);
INSERT INTO profile VALUES (1, 7.5, '["CSE"]', 2028, 0);
INSERT INTO opportunity VALUES (1, 'Acme', 'Intern', 'Applied');
INSERT INTO notice_version VALUES (
    1, 1, 1, 'Old text', 0, NULL, NULL, NULL, '2027-01-15', '2027-01-01T10:00:00'
);
"""


def test_all_branches_none_and_a_list_stay_different(path):
    choices = [Branches.ALL, None, frozenset({"CSE"}), frozenset({"all"})]
    with closing(db.connect(path)) as conn:
        ids = [add(conn, Criteria(branches=choice)) for choice in choices]
    with closing(db.connect(path)) as conn:
        loaded = [db.list_versions(conn, i)[0].criteria.branches for i in ids]
    assert loaded == choices


def test_class_marks_in_the_profile_can_be_missing_or_zero(conn):
    for marks in ((None, None), (82.5, 0)):
        profile = Profile(7.1, ("IT",), 2027, 1, *marks)
        db.save_profile(conn, profile)
        assert db.load_profile(conn) == profile


# Flags

FLAGS = (Flag("min_class_12", "Look again."), Flag("pay", "And here."))


def test_flags_are_saved_until_resolved_and_the_version_is_unchanged(path):
    with closing(db.connect(path)) as conn:
        opportunity_id = add(conn, replace(FULL, flags=FLAGS))
        db.add_version(conn, opportunity_id, "Revised", FULL, None)
    with closing(db.connect(path)) as conn:
        first, second = db.list_versions(conn, opportunity_id)
        assert first.criteria.flags == FLAGS
        assert second.criteria.flags == ()
        db.resolve_flag(conn, opportunity_id, first.criteria.flags[0].id)
        [first, _] = db.list_versions(conn, opportunity_id)
        assert first.criteria == replace(FULL, flags=FLAGS[1:])


def test_latest_version_brings_its_flags(conn):
    opportunity_id = add(conn, replace(FULL, flags=FLAGS))
    assert db.get_opportunity(conn, opportunity_id).latest.criteria.flags == FLAGS
    assert db.list_opportunities(conn)[0].latest.criteria.flags == FLAGS


def test_a_flag_is_only_resolved_through_its_own_opportunity(conn):
    first, second = add(conn, replace(FULL, flags=FLAGS)), add(conn)
    flag = db.get_opportunity(conn, first).latest.criteria.flags[0]
    db.resolve_flag(conn, second, flag.id)
    assert db.get_opportunity(conn, first).latest.criteria.flags == FLAGS


def test_delete_also_removes_flags(conn):
    db.delete_opportunity(conn, add(conn, replace(FULL, flags=FLAGS)))
    assert count(conn, "notice_flag") == 0


# The model's answer, and the held-out set


def add_read(conn, text, checked=True):
    result = ModelResult("groq some/model", "{}", date(2027, 1, 5), text)
    return db.add_opportunity(
        conn, "Acme", "Intern", text, FULL, None, result=result, checked=checked
    )


def correct(conn, opportunity_id, checked, version=1):
    db.correct_version(
        conn, opportunity_id, version, "Fixed", ZEROS, None, checked=checked
    )


def sets(conn):
    return [
        {saved.opportunity_id for saved in db.list_checked(conn, held_out)}
        for held_out in (False, True)
    ]


def test_every_third_checked_notice_is_held_out(conn):
    add(conn)  # filled in by hand
    ids = [add_read(conn, f"Notice {n}") for n in range(7)]
    add_read(conn, "Not ticked", checked=False)
    assert sets(conn) == [{ids[i] for i in (0, 1, 3, 4, 6)}, {ids[2], ids[5]}]


def test_the_set_never_changes_once_chosen(path):
    with closing(db.connect(path)) as conn:
        ids = [add_read(conn, f"Notice {n}") for n in range(6)]
        correct(conn, ids[2], checked=False)
        assert sets(conn)[1] == {ids[5]}  # unticked, so it does not count for now
        db.delete_opportunity(conn, ids[0])
        late = add_read(conn, "Late", checked=False)
        correct(conn, late, checked=True)  # the seventh to be ticked
        correct(conn, ids[2], checked=True)
    with closing(db.connect(path)) as conn:
        assert sets(conn) == [{ids[1], ids[3], ids[4], late}, {ids[2], ids[5]}]


def test_the_same_text_is_never_in_both_sets(conn):
    ids = [add_read(conn, text) for text in ("One", "Two", "Three", " three ", "Four")]
    assert sets(conn) == [{ids[0], ids[1], ids[4]}, {ids[2], ids[3]}]


def test_a_revision_never_counts(conn):
    opportunity_id = add_read(conn, "Text", checked=False)
    result = ModelResult("m", "{}", date(2027, 1, 5), "Revised")
    db.add_version(conn, opportunity_id, "Revised", FULL, None, result=result)
    correct(conn, opportunity_id, checked=True, version=2)
    assert sets(conn) == [set(), set()]


def test_correcting_an_unknown_version_is_an_error(conn):
    with pytest.raises(LookupError):
        correct(conn, add(conn), checked=False, version=2)


def test_a_failed_correction_changes_nothing(conn):
    opportunity_id = add_read(conn, "Text", checked=False)
    before = db.list_versions(conn, opportunity_id)
    conn.execute(
        "CREATE TRIGGER broken BEFORE UPDATE ON model_result "
        "BEGIN SELECT RAISE(ABORT, 'tick failed'); END"
    )
    with pytest.raises(sqlite3.IntegrityError, match="tick failed"):
        correct(conn, opportunity_id, checked=True)
    assert db.list_versions(conn, opportunity_id) == before


def test_delete_also_removes_the_models_answer(conn):
    db.delete_opportunity(conn, add_read(conn, "Text"))
    assert count(conn, "model_result") == 0

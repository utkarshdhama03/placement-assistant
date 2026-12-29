"""Save and load everything in one SQLite file. No web code here."""

import json
import sqlite3
from dataclasses import dataclass
from datetime import date, datetime
from enum import Enum

from eligibility import Branches, Criteria, Flag, Profile

# A NULL in a criteria column or in deadline means the notice did not say.
SCHEMA = """
CREATE TABLE IF NOT EXISTS profile (
    id INTEGER PRIMARY KEY CHECK (id = 1),  -- only one row: me
    cgpa REAL NOT NULL,
    branches TEXT NOT NULL,                 -- JSON list
    graduation_year INTEGER NOT NULL,
    active_backlogs INTEGER NOT NULL,
    class_10 REAL,                          -- percentage, NULL if not entered
    class_12 REAL
);

CREATE TABLE IF NOT EXISTS opportunity (
    id INTEGER PRIMARY KEY,
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    stage TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notice_version (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunity (id),
    version INTEGER NOT NULL,
    original_text TEXT NOT NULL,
    min_cgpa REAL,
    branches TEXT,                          -- JSON list, or "all"
    graduation_years TEXT,                  -- JSON list
    max_active_backlogs INTEGER,
    deadline TEXT,                          -- YYYY-MM-DD, so text sorts by date
    created_at TEXT NOT NULL,
    pay TEXT,
    skills TEXT,                            -- JSON list
    min_class_10 REAL,                      -- percentage
    min_class_12 REAL,
    other_requirements TEXT,                -- JSON list
    other_requirements_met INTEGER,         -- 1 if I ticked that I meet them all
    UNIQUE (opportunity_id, version)
);

CREATE TABLE IF NOT EXISTS notice_flag (
    id INTEGER PRIMARY KEY,
    notice_version_id INTEGER NOT NULL REFERENCES notice_version (id),
    field TEXT NOT NULL,
    message TEXT NOT NULL,
    resolved_at TEXT                        -- NULL until I resolve it
);

-- What the model answered, kept apart from the values I corrected.
-- A version filled in by hand has no row here.
CREATE TABLE IF NOT EXISTS model_result (
    notice_version_id INTEGER PRIMARY KEY REFERENCES notice_version (id),
    model TEXT NOT NULL,
    raw TEXT NOT NULL,                      -- the model's exact answer
    received TEXT NOT NULL,                 -- the date it was given, YYYY-MM-DD
    read_text TEXT NOT NULL,                -- the notice text it was given
    checked INTEGER NOT NULL DEFAULT 0,     -- 1 if I checked every field
    check_number INTEGER                    -- set at the first tick, then never changed
);

CREATE TABLE IF NOT EXISTS stage_change (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunity (id),
    old_stage TEXT NOT NULL,
    new_stage TEXT NOT NULL,
    changed_at TEXT NOT NULL
);

-- My master resume and my search settings, one row each.
CREATE TABLE IF NOT EXISTS document (
    name TEXT PRIMARY KEY,
    data TEXT NOT NULL                      -- JSON
);

-- Jobs the search found. They stay here until I save or dismiss them.
CREATE TABLE IF NOT EXISTS found_job (
    id INTEGER PRIMARY KEY,
    company_key TEXT NOT NULL,              -- simplified, to find the same job again
    title_key TEXT NOT NULL,
    status TEXT NOT NULL,                   -- new, saved or dismissed
    data TEXT NOT NULL,                     -- JSON
    opportunity_id INTEGER REFERENCES opportunity (id),
    pasted TEXT                             -- JSON ModelResult for a description I pasted
);

-- Each place a found job is listed. The same job can come from two sources.
CREATE TABLE IF NOT EXISTS found_source (
    source TEXT NOT NULL,
    source_id TEXT NOT NULL,
    job_id INTEGER NOT NULL REFERENCES found_job (id),
    url TEXT NOT NULL,
    posted TEXT,                            -- YYYY-MM-DD
    PRIMARY KEY (source, source_id)
);

-- What I prepared for one saved opportunity, until I send it or start again.
CREATE TABLE IF NOT EXISTS application (
    opportunity_id INTEGER PRIMARY KEY REFERENCES opportunity (id),
    data TEXT NOT NULL,                     -- JSON
    updated_at TEXT NOT NULL
);

-- Every email that was sent, waits, or was not sent and why. Rows are never deleted.
CREATE TABLE IF NOT EXISTS outbox (
    id INTEGER PRIMARY KEY,
    opportunity_id INTEGER REFERENCES opportunity (id),  -- NULL once I delete it
    company TEXT NOT NULL,
    role TEXT NOT NULL,
    recipient TEXT NOT NULL DEFAULT '',     -- the real one, also in test mode
    subject TEXT NOT NULL DEFAULT '',
    test INTEGER NOT NULL,
    auto INTEGER NOT NULL,
    status TEXT NOT NULL,                   -- see applications.py
    reason TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    due_at TEXT,                            -- when a waiting email may go
    finished_at TEXT,
    draft_key TEXT NOT NULL DEFAULT '',
    raw BLOB                                -- the exact email, with the PDF
);

CREATE TABLE IF NOT EXISTS search_run (
    id INTEGER PRIMARY KEY,
    started_at TEXT NOT NULL,
    finished_at TEXT,                       -- NULL while running, or if it was stopped
    results TEXT NOT NULL                   -- JSON, one item for each source
);
"""


class Stage(Enum):
    SAVED = "Saved"
    APPLIED = "Applied"
    TEST = "Test"
    INTERVIEW = "Interview"
    OFFER = "Offer"
    REJECTED = "Rejected"
    WITHDRAWN = "Withdrawn"


@dataclass(frozen=True)
class ModelResult:
    """One answer from a model, and what it was asked."""

    model: str
    raw: str
    received: date
    read_text: str


@dataclass(frozen=True)
class NoticeVersion:
    version: int
    original_text: str
    criteria: Criteria
    deadline: date | None
    created_at: datetime
    pay: str | None = None
    skills: tuple[str, ...] | None = None
    checked: bool | None = None  # None: filled in by hand, so there is no result

    @property
    def can_be_measured(self) -> bool:
        """A revision keeps values its own text may not mention, so it cannot."""
        return self.version == 1 and self.checked is not None


@dataclass(frozen=True)
class CheckedNotice:
    """A notice for evaluate.py: what the model said, and my own values."""

    opportunity_id: int
    company: str
    role: str
    notice: NoticeVersion
    result: ModelResult


@dataclass(frozen=True)
class Opportunity:
    id: int
    company: str
    role: str
    stage: Stage
    latest: NoticeVersion


@dataclass(frozen=True)
class StageChange:
    old: Stage
    new: Stage
    changed_at: datetime


def connect(path) -> sqlite3.Connection:
    """Open the database file, creating it and its tables if needed.

    The caller must close the connection.
    """
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row  # read columns by name
    conn.execute("PRAGMA foreign_keys = ON")  # SQLite needs this on every connection
    conn.executescript(SCHEMA)
    _add_missing_columns(conn)
    return conn


# Columns added after the first version of each table.
_ADDED_COLUMNS = {
    "profile": {"class_10": "REAL", "class_12": "REAL"},
    "notice_version": {
        "pay": "TEXT",
        "skills": "TEXT",
        "min_class_10": "REAL",
        "min_class_12": "REAL",
        "other_requirements": "TEXT",
        "other_requirements_met": "INTEGER",
    },
    "found_job": {"pasted": "TEXT"},
    "found_source": {"posted": "TEXT"},
}


def _add_missing_columns(conn) -> None:
    """Upgrade an older database. Old rows keep their data and get NULL here."""
    for table, columns in _ADDED_COLUMNS.items():
        existing = {row["name"] for row in conn.execute(f"PRAGMA table_info({table})")}
        for column, kind in columns.items():
            if column not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {kind}")


# Profile


def save_profile(conn, profile: Profile) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO profile (id, cgpa, branches, graduation_year, "
            "active_backlogs, class_10, class_12) VALUES (1, ?, ?, ?, ?, ?, ?)",
            (
                profile.cgpa,
                json.dumps(profile.branches),
                profile.graduation_year,
                profile.active_backlogs,
                profile.class_10,
                profile.class_12,
            ),
        )


def load_profile(conn) -> Profile | None:
    """Return my profile, or None if I have not saved one yet."""
    row = conn.execute("SELECT * FROM profile").fetchone()
    if row is None:
        return None
    return Profile(
        cgpa=row["cgpa"],
        branches=tuple(json.loads(row["branches"])),
        graduation_year=row["graduation_year"],
        active_backlogs=row["active_backlogs"],
        class_10=row["class_10"],
        class_12=row["class_12"],
    )


# Opportunities and notice versions


def add_opportunity(
    conn,
    company: str,
    role: str,
    text: str,
    criteria: Criteria,
    deadline: date | None,
    pay: str | None = None,
    skills: tuple[str, ...] | None = None,
    result: ModelResult | None = None,
    checked: bool = False,
) -> int:
    """Save an opportunity and version 1 of its notice together. Return its id.

    result is None if I filled the notice in by hand. Then checked means nothing.
    """
    with conn:  # one transaction: both rows are saved, or neither
        opportunity_id = conn.execute(
            "INSERT INTO opportunity (company, role, stage) VALUES (?, ?, ?)",
            (company, role, Stage.SAVED.value),
        ).lastrowid
        version_id = _insert_version(
            conn, opportunity_id, text, criteria, deadline, pay, skills, result
        )
        _set_checked(conn, version_id, checked)
    return opportunity_id


def add_version(
    conn,
    opportunity_id: int,
    text: str,
    criteria: Criteria,
    deadline: date | None,
    pay: str | None = None,
    skills: tuple[str, ...] | None = None,
    result: ModelResult | None = None,
) -> None:
    """Save a revised notice as a new row. Older versions are never changed."""
    with conn:
        _insert_version(
            conn, opportunity_id, text, criteria, deadline, pay, skills, result
        )


def correct_version(
    conn,
    opportunity_id: int,
    version: int,
    text: str,
    criteria: Criteria,
    deadline: date | None,
    pay: str | None = None,
    skills: tuple[str, ...] | None = None,
    checked: bool = False,
) -> None:
    """Fix my own mistakes in a saved version. The model's result is not touched."""
    with conn:
        row = conn.execute(
            "SELECT id FROM notice_version WHERE opportunity_id = ? AND version = ?",
            (opportunity_id, version),
        ).fetchone()
        if row is None:
            raise LookupError(f"No version {version} of opportunity {opportunity_id}")
        columns = _version_columns(text, criteria, deadline, pay, skills)
        conn.execute(
            f"UPDATE notice_version SET {', '.join(f'{c} = ?' for c in columns)} "
            "WHERE id = ?",
            (*columns.values(), row["id"]),
        )
        _update_flags(conn, row["id"], criteria.flags)
        if version == 1:
            _set_checked(conn, row["id"], checked)


def _update_flags(conn, version_id: int, flags: tuple[Flag, ...]) -> None:
    """Resolve the open flags that are not in flags, and add the new ones."""
    wanted = {(flag.field, flag.message) for flag in flags}
    open_flags = conn.execute(
        "SELECT * FROM notice_flag WHERE notice_version_id = ? AND resolved_at IS NULL",
        (version_id,),
    ).fetchall()
    for row in open_flags:
        if (row["field"], row["message"]) not in wanted:
            conn.execute(
                "UPDATE notice_flag SET resolved_at = ? WHERE id = ?", (_now(), row["id"])
            )
    existing = {(row["field"], row["message"]) for row in open_flags}
    _insert_flags(
        conn, version_id, [f for f in flags if (f.field, f.message) not in existing]
    )


def _insert_flags(conn, version_id: int, flags) -> None:
    conn.executemany(
        "INSERT INTO notice_flag (notice_version_id, field, message) VALUES (?, ?, ?)",
        [(version_id, flag.field, flag.message) for flag in flags],
    )


def _version_columns(text, criteria, deadline, pay, skills) -> dict:
    """Return the columns I can correct later, ready to store."""
    return {
        "original_text": text,
        "min_cgpa": criteria.min_cgpa,
        "branches": _branches_to_json(criteria.branches),
        "graduation_years": _set_to_json(criteria.graduation_years),
        "max_active_backlogs": criteria.max_active_backlogs,
        "deadline": None if deadline is None else deadline.isoformat(),
        "pay": pay,
        "skills": _tuple_to_json(skills),
        "min_class_10": criteria.min_class_10,
        "min_class_12": criteria.min_class_12,
        "other_requirements": _tuple_to_json(criteria.other_requirements),
        "other_requirements_met": int(criteria.other_requirements_met),
    }


def _insert_version(
    conn, opportunity_id, text, criteria, deadline, pay, skills, result
) -> int:
    next_version = conn.execute(
        "SELECT COALESCE(MAX(version), 0) + 1 FROM notice_version "
        "WHERE opportunity_id = ?",
        (opportunity_id,),
    ).fetchone()[0]
    columns = {
        "opportunity_id": opportunity_id,
        "version": next_version,
        "created_at": _now(),
    } | _version_columns(text, criteria, deadline, pay, skills)
    version_id = conn.execute(
        f"INSERT INTO notice_version ({', '.join(columns)}) "
        f"VALUES ({', '.join('?' * len(columns))})",
        tuple(columns.values()),
    ).lastrowid
    _insert_flags(conn, version_id, criteria.flags)
    if result is not None:
        conn.execute(
            "INSERT INTO model_result (notice_version_id, model, raw, received, "
            "read_text) VALUES (?, ?, ?, ?, ?)",
            (
                version_id,
                result.model,
                result.raw,
                result.received.isoformat(),
                result.read_text,
            ),
        )
    return version_id


# Checked notices, for measuring accuracy

HELD_OUT_EVERY = 3  # changing this would move notices between the two sets


def same_text(text: str) -> str:
    """Two texts that differ only in spacing or capitals give the same value."""
    return " ".join(text.split()).casefold()


def _set_checked(conn, version_id: int, checked: bool) -> None:
    """Record the tick. Does nothing if I filled the version in by hand.

    The first tick gives the notice a number that never changes, even if I untick
    it. Every third number is held out. A notice saved twice, such as once for
    each role, shares one number, so it cannot be in both sets.
    """
    row = conn.execute(
        "SELECT * FROM model_result WHERE notice_version_id = ?", (version_id,)
    ).fetchone()
    if row is None:
        return
    number = row["check_number"]
    if checked and number is None:
        numbered = conn.execute(
            "SELECT read_text, check_number FROM model_result "
            "WHERE check_number IS NOT NULL"
        ).fetchall()
        numbers = {same_text(r["read_text"]): r["check_number"] for r in numbered}
        following = max(numbers.values(), default=0) + 1
        number = numbers.get(same_text(row["read_text"]), following)
    conn.execute(
        "UPDATE model_result SET checked = ?, check_number = ? "
        "WHERE notice_version_id = ?",
        (int(checked), number, version_id),
    )


def list_checked(conn, held_out: bool) -> list[CheckedNotice]:
    """Return one set of checked notices. The other set is not even read."""
    rows = conn.execute(
        f"SELECT o.company, o.role, m.model, m.raw, m.received, m.read_text, v.*, "
        f"{_EXTRAS} FROM model_result AS m "
        "JOIN notice_version AS v ON v.id = m.notice_version_id "
        "JOIN opportunity AS o ON o.id = v.opportunity_id "
        "WHERE m.checked = 1 AND (m.check_number % ? = 0) = ? ORDER BY o.id",
        (HELD_OUT_EVERY, held_out),
    )
    return [
        CheckedNotice(
            opportunity_id=row["opportunity_id"],
            company=row["company"],
            role=row["role"],
            notice=_to_version(row),
            result=ModelResult(
                row["model"],
                row["raw"],
                date.fromisoformat(row["received"]),
                row["read_text"],
            ),
        )
        for row in rows
    ]


# For version v: its unresolved flags as one JSON list, and whether I checked it.
_EXTRAS = """
(SELECT json_group_array(json_array(f.id, f.field, f.message))
 FROM notice_flag AS f
 WHERE f.notice_version_id = v.id AND f.resolved_at IS NULL) AS flags,
(SELECT r.checked FROM model_result AS r WHERE r.notice_version_id = v.id) AS checked
"""

# Each opportunity joined with its newest notice version.
_WITH_LATEST = f"""
SELECT o.company, o.role, o.stage, v.*, {_EXTRAS}
FROM opportunity AS o
JOIN notice_version AS v ON v.opportunity_id = o.id
WHERE v.version = (
    SELECT MAX(version) FROM notice_version WHERE opportunity_id = o.id
)
"""


def list_opportunities(conn) -> list[Opportunity]:
    """Return every opportunity, earliest deadline first and no deadline last."""
    rows = conn.execute(
        _WITH_LATEST + "ORDER BY v.deadline IS NULL, v.deadline, o.id"
    )
    return [_to_opportunity(row) for row in rows]


def get_opportunity(conn, opportunity_id: int) -> Opportunity | None:
    row = conn.execute(_WITH_LATEST + "AND o.id = ?", (opportunity_id,)).fetchone()
    return None if row is None else _to_opportunity(row)


def list_versions(conn, opportunity_id: int) -> list[NoticeVersion]:
    """Return every version of one notice, oldest first."""
    rows = conn.execute(
        f"SELECT v.*, {_EXTRAS} FROM notice_version AS v "
        "WHERE opportunity_id = ? ORDER BY version",
        (opportunity_id,),
    )
    return [_to_version(row) for row in rows]


def resolve_flag(conn, opportunity_id: int, flag_id: int) -> None:
    """Mark a flag as checked. The values of the version are not changed."""
    with conn:
        conn.execute(
            "UPDATE notice_flag SET resolved_at = ? "
            "WHERE id = ? AND resolved_at IS NULL AND notice_version_id IN "
            "(SELECT id FROM notice_version WHERE opportunity_id = ?)",
            (_now(), flag_id, opportunity_id),
        )


def rename_opportunity(conn, opportunity_id: int, company: str, role: str) -> None:
    with conn:
        conn.execute(
            "UPDATE opportunity SET company = ?, role = ? WHERE id = ?",
            (company, role, opportunity_id),
        )


def delete_opportunity(conn, opportunity_id: int, keep_found: bool = False) -> None:
    """Delete an opportunity with all its versions and stage history.

    With keep_found, the job it came from goes back to the found jobs.
    """
    with conn:  # rows that point at the opportunity must go first
        for table in ("notice_flag", "model_result"):
            conn.execute(
                f"DELETE FROM {table} WHERE notice_version_id IN "
                "(SELECT id FROM notice_version WHERE opportunity_id = ?)",
                (opportunity_id,),
            )
        # Otherwise it stays marked as saved, so that a search cannot bring it back.
        conn.execute(
            "UPDATE found_job SET opportunity_id = NULL, status = ? WHERE opportunity_id = ?",
            ("new" if keep_found else "saved", opportunity_id),
        )
        # The log stays, but an email that waits must not go. Cancelled also means that
        # autonomous mode does not make it again.
        conn.execute(
            "UPDATE outbox SET status = 'cancelled', reason = 'You deleted the opportunity.' "
            "WHERE opportunity_id = ? AND status IN ('held', 'ready')",
            (opportunity_id,),
        )
        conn.execute(
            "UPDATE outbox SET opportunity_id = NULL WHERE opportunity_id = ?", (opportunity_id,)
        )
        for table in ("application", "stage_change", "notice_version"):
            conn.execute(
                f"DELETE FROM {table} WHERE opportunity_id = ?", (opportunity_id,)
            )
        conn.execute("DELETE FROM opportunity WHERE id = ?", (opportunity_id,))


# Stages


def change_stage(conn, opportunity_id: int, new: Stage) -> None:
    """Change the stage and record the change together."""
    with conn:
        row = conn.execute(
            "SELECT stage FROM opportunity WHERE id = ?", (opportunity_id,)
        ).fetchone()
        if row is None:
            raise LookupError(f"No opportunity with id {opportunity_id}")
        if row["stage"] == new.value:
            return  # nothing changed, so there is nothing to record
        conn.execute(
            "UPDATE opportunity SET stage = ? WHERE id = ?",
            (new.value, opportunity_id),
        )
        conn.execute(
            "INSERT INTO stage_change (opportunity_id, old_stage, new_stage, "
            "changed_at) VALUES (?, ?, ?, ?)",
            (opportunity_id, row["stage"], new.value, _now()),
        )


def list_stage_changes(conn, opportunity_id: int) -> list[StageChange]:
    """Return the stage changes of one opportunity, oldest first."""
    rows = conn.execute(
        "SELECT * FROM stage_change WHERE opportunity_id = ? ORDER BY id",
        (opportunity_id,),
    )
    return [
        StageChange(
            Stage(row["old_stage"]),
            Stage(row["new_stage"]),
            datetime.fromisoformat(row["changed_at"]),
        )
        for row in rows
    ]


# Converting between Python values and database values


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _set_to_json(values: frozenset | None) -> str | None:
    return None if values is None else json.dumps(sorted(values))


def _tuple_to_json(values: tuple | None) -> str | None:
    """Unlike a set, a tuple keeps its order."""
    return None if values is None else json.dumps(values)


def _json_to_tuple(text: str | None) -> tuple | None:
    return None if text is None else tuple(json.loads(text))


def _json_to_set(text: str | None) -> frozenset | None:
    return None if text is None else frozenset(json.loads(text))


def _branches_to_json(branches: frozenset | Branches | None) -> str | None:
    """Store "all" as a JSON string, so it cannot be mistaken for a list of names."""
    if branches is Branches.ALL:
        return json.dumps(Branches.ALL.value)
    return _set_to_json(branches)


def _json_to_branches(text: str | None) -> frozenset | Branches | None:
    if text is not None and json.loads(text) == Branches.ALL.value:
        return Branches.ALL
    return _json_to_set(text)


def _to_version(row) -> NoticeVersion:
    deadline = row["deadline"]
    return NoticeVersion(
        version=row["version"],
        original_text=row["original_text"],
        criteria=Criteria(
            min_cgpa=row["min_cgpa"],
            branches=_json_to_branches(row["branches"]),
            graduation_years=_json_to_set(row["graduation_years"]),
            max_active_backlogs=row["max_active_backlogs"],
            min_class_10=row["min_class_10"],
            min_class_12=row["min_class_12"],
            other_requirements=_json_to_tuple(row["other_requirements"]),
            other_requirements_met=bool(row["other_requirements_met"]),
            flags=tuple(
                Flag(name, message, flag_id)
                for flag_id, name, message in sorted(json.loads(row["flags"]))
            ),
        ),
        deadline=None if deadline is None else date.fromisoformat(deadline),
        created_at=datetime.fromisoformat(row["created_at"]),
        pay=row["pay"],
        skills=_json_to_tuple(row["skills"]),
        checked=None if row["checked"] is None else bool(row["checked"]),
    )


def _to_opportunity(row) -> Opportunity:
    return Opportunity(
        id=row["opportunity_id"],
        company=row["company"],
        role=row["role"],
        stage=Stage(row["stage"]),
        latest=_to_version(row),
    )

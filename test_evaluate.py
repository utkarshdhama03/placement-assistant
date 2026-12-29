import json
from contextlib import closing
from datetime import date

import pytest

import database as db
import evaluate
from eligibility import Branches, Criteria
from evaluate import compare_field, find_notices, score_all
from extraction import Extraction, Found
from providers import ExtractionError, Unavailable
from test_app import ANSWER, PASTED

RECEIVED = date(2027, 1, 5)
# What the model's made-up answer gives after the checks.
CORRECT = Criteria(min_cgpa=6.5, max_active_backlogs=0)
DEADLINE = date(2027, 1, 20)


@pytest.fixture
def path(tmp_path, monkeypatch):
    """Point the script at a throwaway database, never my real one."""
    path = tmp_path / "test.db"
    monkeypatch.setattr(evaluate, "DB_PATH", path)
    return path


def save(path, text="", criteria=CORRECT, model="groq a/model", raw=None, **changes):
    """Save a checked notice whose text starts with the made-up one."""
    text = f"{PASTED['text']}. {text}"
    raw = json.dumps(ANSWER) if raw is None else raw
    options = {
        "company": "Acme",
        "role": "Intern",
        "text": text,
        "criteria": criteria,
        "deadline": DEADLINE,
        "skills": ("SQL",),
        "result": db.ModelResult(model, raw, RECEIVED, text),
        "checked": True,
    }
    with closing(db.connect(path)) as conn:
        return db.add_opportunity(conn, **options | changes)


def find(path, held_out=False):
    with closing(db.connect(path)) as conn:
        return find_notices(conn, held_out)


@pytest.mark.parametrize(
    "name, expected, got, result",
    [
        ("min_cgpa", 7.0, 7, "correct"),
        ("min_cgpa", None, None, "correct"),
        ("min_cgpa", 7.0, 6.5, "wrong"),
        ("min_cgpa", 7.0, None, "missed"),
        ("min_cgpa", None, 7.0, "invented"),
        ("max_active_backlogs", 0, None, "missed"),
        ("max_active_backlogs", None, 0, "invented"),
        ("company", "Acme  Ltd", "acme ltd", "correct"),
        ("branches", ["CSE", "IT"], ["it", "cse"], "correct"),
        ("branches", ["CSE", "IT"], ["CSE"], "wrong"),
        ("pay", "Rs 25,000 per month", "Stipend: Rs 25000 pm", "correct"),
        ("pay", "Rs 25,000", "Rs 20,000", "wrong"),
        ("min_class_10", 60, None, "missed"),
        ("other_requirements", ["60% throughout"], ["Degree marks: 60% throughout"], "correct"),
        ("other_requirements", ["No gap year"], ["no gap year allowed"], "correct"),
        ("other_requirements", ["No gap year"], ["No gap year", "Age < 25"], "wrong"),
        ("other_requirements", None, ["Age < 25"], "invented"),
        ("deadline", date(2027, 1, 5), date(2027, 1, 5), "correct"),
    ],
)
def test_compare_field(name, expected, got, result):
    assert compare_field(name, expected, got) == result


def test_only_notices_with_a_reliable_answer_count(path):
    good = save(path, "good")
    save(path, "by hand", result=None)
    save(path, "unticked", checked=False)
    save(path, "good", role="Second role")
    changed = save(path, "changed", checked=False)
    with closing(db.connect(path)) as conn:
        db.correct_version(
            conn, changed, 1, "Another text", CORRECT, DEADLINE, checked=True
        )
    ready, left_out = find(path)
    assert [notice.id for notice in ready] == [good]
    assert left_out == {
        "second copy of the same text": 1,
        "text changed after the model read it": 1,
    }


def test_a_notice_whose_roles_differ_does_not_count(path):
    roles = [
        {"name": "Intern", "own_criteria": "CGPA 6.5"},
        {"name": "Trainee", "own_criteria": "CGPA 6"},
    ]
    save(path, raw=json.dumps(ANSWER | {"roles": roles}))
    assert find(path) == ([], {"roles with different criteria": 1})


def test_my_values_become_the_answers(path):
    criteria = Criteria(
        branches=Branches.ALL, graduation_years=frozenset({2028}), min_cgpa=0
    )
    save(path, criteria=criteria)
    [notice], _ = find(path)
    assert notice.answers["branches"] is Branches.ALL
    assert notice.answers["graduation_years"] == [2028]
    assert notice.answers["min_cgpa"] == 0
    assert notice.answers["min_class_10"] is None
    assert (notice.answers["company"], notice.answers["skills"]) == ("Acme", ["SQL"])


def test_saved_results_are_scored_for_each_model_without_asking(
    path, monkeypatch, capsys
):
    monkeypatch.setattr(evaluate, "ask_model", lambda *_: pytest.fail("asked a model"))
    save(path, "one")
    wrong = save(path, "two", Criteria(min_cgpa=7, max_active_backlogs=0), "groq b/model")
    evaluate.main([])
    first, second = capsys.readouterr().out.split("Saved results from ")[1:]
    assert first.startswith("groq a/model, notices: 1")
    assert "Mistakes:\n  none" in first
    assert second.startswith("groq b/model, notices: 1")
    assert f"{wrong}: min_cgpa wrong: expected 7.0, got 6.5" in second


def test_scores_are_counted_and_a_failed_notice_is_not_hidden(path):
    save(path, "good", Criteria(min_cgpa=7))
    failed = save(path, "fails", Criteria(min_cgpa=6))
    ready, _ = find(path)

    def extract(text, received):
        assert received == RECEIVED
        if "fails" in text:
            raise ExtractionError("no answer")
        return Extraction(min_cgpa=Found(value=7.0), pay=Found(value="10k"))

    totals, mistakes, times = score_all(ready, extract)
    assert totals["min_cgpa"] == {"correct": 1, "missed": 1}
    assert totals["pay"] == {"invented": 1, "correct": 1}
    assert len(times) == 2
    assert any(line.startswith(f"{failed}: extraction failed") for line in mistakes)


def test_all_branches_is_compared_as_its_own_value():
    assert compare_field("branches", Branches.ALL, Branches.ALL) == "correct"
    assert compare_field("branches", Branches.ALL, ["CSE"]) == "wrong"
    assert compare_field("branches", None, Branches.ALL) == "invented"


def test_rate_limits_are_waited_out_and_not_counted_as_mistakes(path):
    save(path)
    ready, _ = find(path)
    replies = [Unavailable("limit", retry_after=5), evaluate.replay(ready[0])]
    waits = []

    def extract(text, received):
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    totals, mistakes, times = score_all(ready, extract, waits.append)
    assert totals["min_cgpa"] == {"correct": 1}
    assert (mistakes, len(times), waits) == ([], 1, [6])


@pytest.mark.parametrize("wait", [None, 3600])
def test_measuring_stops_when_the_provider_cannot_be_used(path, wait):
    save(path)
    ready, _ = find(path)

    def extract(text, received):
        raise Unavailable("bad key", retry_after=wait)

    with pytest.raises(Unavailable):
        score_all(ready, extract, lambda _: pytest.fail("should not wait"))


@pytest.mark.parametrize(
    "arguments, label",
    [
        (["--rerun"], "groq qwen/qwen3.8-27b"),
        (["--provider", "groq", "--model", "openai/gpt-oss-120b"], "groq openai/gpt-oss-120b"),
        (["--provider", "ollama"], "ollama qwen3:8b"),
    ],
)
def test_any_model_can_be_asked_again(path, monkeypatch, capsys, arguments, label):
    save(path)
    used = []

    def ask(instructions, notice, schema, settings):
        used.append((settings.label, notice))
        return json.dumps(ANSWER)

    monkeypatch.setattr(evaluate, "ask_model", ask)
    evaluate.main(arguments)
    [(name, text)] = used
    assert name == label
    assert text.startswith(PASTED["text"])
    out = capsys.readouterr().out
    assert f"New results from {label}, notices: 1" in out
    assert "Mistakes:\n  none" in out


def test_no_scores_are_shown_when_the_provider_fails(path, monkeypatch, capsys):
    save(path)

    def ask(*_):
        raise Unavailable("no key")

    monkeypatch.setattr(evaluate, "ask_model", ask)
    with pytest.raises(SystemExit, match="no key.*No accuracy"):
        evaluate.main(["--rerun"])
    assert "correct" not in capsys.readouterr().out


def test_one_notice_can_be_picked(path, capsys):
    save(path, "one")
    second = save(path, "two")
    evaluate.main([str(second)])
    assert "notices: 1" in capsys.readouterr().out


def test_nothing_to_measure_is_said_and_no_database_is_made(path):
    with pytest.raises(SystemExit, match="no database yet"):
        evaluate.main([])
    assert not path.exists()
    save(path, checked=False)
    with pytest.raises(SystemExit, match="No checked notices"):
        evaluate.main([])


def test_an_answer_that_no_longer_fits_stops_instead_of_scoring_badly(path):
    save(path, raw='{"old": "shape"}')
    with pytest.raises(SystemExit, match="--rerun"):
        evaluate.main([])


# Held-out notices: nothing but totals may be shown

SECRET = "Zebracorp"


@pytest.fixture
def held_out(path):
    save(path, "one")
    save(path, "two")
    # Wrong in several fields, so a leak would show up under Mistakes.
    save(path, SECRET, Criteria(min_cgpa=9.87), company=SECRET, pay=SECRET)


def crash(*_):
    raise RuntimeError(SECRET)


def fail(*_):
    raise ExtractionError(SECRET)


@pytest.mark.parametrize("ask", [None, fail, crash, lambda *_: json.dumps(ANSWER)])
def test_held_out_output_is_only_totals(held_out, monkeypatch, capsys, ask):
    monkeypatch.setattr(evaluate, "ask_model", ask)
    message = ""
    try:
        evaluate.main(["--held-out"] + (["--rerun"] if ask else []))
    except SystemExit as stopped:
        message = str(stopped)
    shown = capsys.readouterr()
    everything = shown.out + shown.err + message
    assert SECRET not in everything and "9.87" not in everything
    assert "Mistakes:" not in everything
    assert ("notices: 1" in everything) or ask is crash


def test_held_out_notices_cannot_be_picked_or_seen_in_a_normal_run(held_out, capsys):
    with pytest.raises(SystemExit):
        evaluate.main(["--held-out", "3"])
    with pytest.raises(SystemExit, match="No checked notices"):
        evaluate.main(["3"])
    evaluate.main([])
    shown = capsys.readouterr()
    assert SECRET not in shown.out + shown.err

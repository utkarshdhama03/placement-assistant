"""Measure extraction against the notices I checked in the app.

    python evaluate.py              score the answers saved with the notices
    python evaluate.py --rerun      ask the model in .env again
    python evaluate.py 3 7          only these, by the number in their address
    python evaluate.py --held-out   the held-out notices, totals only

To ask another model again, without changing .env, add one of:

    --provider ollama
    --provider groq --model openai/gpt-oss-120b

My saved values are the answers. Saved results use the model's saved answer with
today's checks, so they cost nothing and also show the effect of changed checks.

A notice counts if a model read it and I ticked "I checked every field against the
notice". These do not count:
- notices filled in by hand
- revisions, because they keep values that the new text may not mention
- notices whose roles have different criteria, which are left blank on purpose
- notices whose text I changed after the model read it
- a second copy of the same text, such as one saved for another role
"""

import argparse
import math
import os
import re
import statistics
import sys
import time
from collections import Counter
from contextlib import closing
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path

import database as db
from extraction import ROLES_DIFFER, Extraction, Found, extract
from providers import ExtractionError, Unavailable, ask_model, load_settings

DB_PATH = Path(
    os.environ.get("PLACEMENT_DB") or Path(__file__).parent / "placement.db"
)
LONGEST_WAIT = 300  # seconds. A longer limit means the daily quota is used up.
RESULTS = ("correct", "wrong", "missed", "invented")
FIELDS = [name for name, item in Extraction() if isinstance(item, Found)]


@dataclass(frozen=True)
class Notice:
    id: int  # the opportunity's number
    text: str
    received: date
    answers: dict
    result: db.ModelResult


def answers_from(saved: db.CheckedNotice) -> dict:
    """Return my saved values in the same shape as the model's."""
    notice, criteria = saved.notice, saved.notice.criteria
    values = {
        "company": saved.company,
        "role": saved.role,
        "deadline": notice.deadline,
        "pay": notice.pay,
        "skills": notice.skills,
    }
    values |= {name: getattr(criteria, name) for name in FIELDS if name not in values}
    return {
        name: list(value) if isinstance(value, (tuple, frozenset)) else value
        for name, value in values.items()
    }


def replay(notice: Notice) -> Extraction:
    """Check the saved answer again, without asking a model."""
    try:
        return extract(notice.text, notice.received, lambda *_: notice.result.raw)
    except ExtractionError:
        raise Unavailable(
            "A saved answer no longer fits the program. Use --rerun."
        ) from None


def find_notices(conn, held_out: bool) -> tuple[list[Notice], Counter]:
    """Return the notices that count, and how many were left out for each reason."""
    ready, left_out, seen = [], Counter(), set()
    for saved in db.list_checked(conn, held_out):
        key = db.same_text(saved.result.read_text)
        notice = Notice(
            saved.opportunity_id,
            saved.result.read_text,
            saved.result.received,
            answers_from(saved),
            saved.result,
        )
        if db.same_text(saved.notice.original_text) != key:
            left_out["text changed after the model read it"] += 1
        elif replay(notice).role.flag == ROLES_DIFFER:
            left_out["roles with different criteria"] += 1
        elif key in seen:
            left_out["second copy of the same text"] += 1
        else:
            seen.add(key)
            ready.append(notice)
    return ready, left_out


def _simplify(name: str, value):
    """Ignore capitals, spacing and order. Pay is compared by its numbers."""
    if isinstance(value, list):
        return {_simplify("", item) for item in value}
    if isinstance(value, str):
        numbers = re.findall(r"\d+(?:\.\d+)?", value.replace(",", ""))
        if name == "pay" and numbers:
            return [float(number) for number in numbers]
        return " ".join(value.split()).casefold()
    return value


def _same_requirements(expected: list[str], got: list[str]) -> bool:
    """The wording may be longer or shorter, but none may be missing or extra."""
    pairs = [
        [a in b or b in a for b in map(_plain, got)] for a in map(_plain, expected)
    ]
    return all(map(any, pairs)) and all(map(any, zip(*pairs)))


def _plain(text: str) -> str:
    return " ".join(text.split()).casefold()


def compare_field(name: str, expected, got) -> str:
    if expected is None:
        return "correct" if got is None else "invented"
    if got is None:
        return "missed"
    if name == "other_requirements":
        same = _same_requirements(expected, got)
    else:
        same = _simplify(name, expected) == _simplify(name, got)
    return "correct" if same else "wrong"


def _extract_patiently(extract, text: str, received: date, wait):
    """Extract, waiting when told to. Return the result and its own time only."""
    while True:
        start = time.perf_counter()
        try:
            return extract(text, received), time.perf_counter() - start
        except Unavailable as error:
            if error.retry_after is None or error.retry_after > LONGEST_WAIT:
                raise
            wait(math.ceil(error.retry_after) + 1)


def score_all(notices: list[Notice], extract=extract, wait=time.sleep):
    """Return the counts for each field, a line for each mistake, and the times.

    Raises Unavailable if the provider cannot be used, because a missing key or a
    lost connection must not look like a mistake by the model.
    """
    totals = {name: Counter() for name in FIELDS}
    mistakes, times = [], []
    for notice in notices:
        start = time.perf_counter()
        try:
            found, seconds = _extract_patiently(
                extract, notice.text, notice.received, wait
            )
        except Unavailable:
            raise
        except ExtractionError as error:
            # Count it as finding nothing, so failures lower the score.
            found, seconds = Extraction(), time.perf_counter() - start
            mistakes.append(f"{notice.id}: extraction failed: {error}")
        times.append(seconds)
        for name in FIELDS:
            expected, got = notice.answers[name], getattr(found, name).value
            result = compare_field(name, expected, got)
            totals[name][result] += 1
            if result != "correct":
                mistakes.append(
                    f"{notice.id}: {name} {result}: "
                    f"expected {expected!r}, got {got!r}"
                )
    return totals, mistakes, times


def show_scores(title: str, totals: dict, mistakes: list[str], held_out: bool) -> None:
    print(f"\n{title}")
    print(f"{'field':<22}" + "".join(f"{result:>10}" for result in RESULTS))
    for name, counts in totals.items():
        print(f"{name:<22}" + "".join(f"{counts[r]:>10}" for r in RESULTS))
    if held_out:
        print("Mistakes are hidden, so these notices cannot influence the prompt.")
    else:
        print("Mistakes:", *(mistakes or ["none"]), sep="\n  ")


def measure_saved(notices: list[Notice], held_out: bool) -> None:
    """Score the saved answers, with one table for each model."""
    for model in sorted({notice.result.model for notice in notices}):
        group = [notice for notice in notices if notice.result.model == model]
        totals, mistakes = {name: Counter() for name in FIELDS}, []
        for notice in group:
            one, wrong, _ = score_all([notice], lambda *_: replay(notice))
            mistakes += wrong
            for name in FIELDS:
                totals[name] += one[name]
        title = f"Saved results from {model}, notices: {len(group)}"
        show_scores(title, totals, mistakes, held_out)


def measure_again(notices: list[Notice], settings, held_out: bool) -> None:
    """Ask a model about every notice, and score its new answers."""
    title = f"New results from {settings.label}, notices: {len(notices)}"
    print(f"Asking {settings.label}, one notice at a time...", flush=True)

    def ask(instructions, notice, schema):
        return ask_model(instructions, notice, schema, settings)

    totals, mistakes, times = score_all(
        notices, lambda text, received: extract(text, received, ask)
    )
    show_scores(title, totals, mistakes, held_out)
    print(
        f"Time per notice: median {statistics.median(times):.0f} s, "
        f"longest {max(times):.0f} s"
    )


def measure(options) -> None:
    if not DB_PATH.exists():
        sys.exit("There is no database yet, so there is no accuracy to report.")
    with closing(db.connect(DB_PATH)) as conn:
        ready, left_out = find_notices(conn, options.held_out)
    for reason, count in left_out.items():
        print(f"Not counted, {reason}: {count}")
    if options.ids:
        ready = [notice for notice in ready if notice.id in options.ids]
    if not ready:
        sys.exit("No checked notices to measure, so there is no accuracy to report.")
    if options.rerun or options.provider or options.model:
        settings = load_settings()
        settings = replace(
            settings,
            provider=options.provider or settings.provider,
            groq_model=options.model or settings.groq_model,
        )
        measure_again(ready, settings, options.held_out)
    else:
        measure_saved(ready, options.held_out)


def main(arguments: list[str]) -> None:
    parser = argparse.ArgumentParser(description="Measure extraction.")
    parser.add_argument("ids", nargs="*", type=int, help="only these notices")
    parser.add_argument("--held-out", action="store_true")
    parser.add_argument("--rerun", action="store_true", help="ask the model again")
    parser.add_argument("--provider", choices=["groq", "ollama"])
    parser.add_argument("--model", help="a Groq model name")
    options = parser.parse_args(arguments)
    if options.held_out and options.ids:
        parser.error("--held-out gives totals only, so it cannot pick notices.")
    try:
        measure(options)
    except Unavailable as error:
        sys.exit(f"Stopped: {error} No accuracy to report.")
    except Exception as error:
        if not options.held_out:
            raise
        # The full error could show the text of a held-out notice.
        sys.exit(f"Stopped by an unexpected {type(error).__name__}.")


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    main(sys.argv[1:])

"""Autonomous mode: send only what every rule in rules.py confirms. No AI is used."""

from datetime import datetime

import applications as apps
import gmail
from rules import EMAIL, Candidate, reasons_to_stop
from sources import SourceError


def run_round(conn, now: datetime, candidates, save) -> None:
    """Send what has waited long enough, then look for new jobs.

    candidates(conn) returns (opportunity or None, found id or None, Candidate) items.
    save(conn, found id) moves a found job to my list and returns the opportunity.
    """
    settings = apps.load_settings(conn)
    if settings.stopped or not settings.auto:
        apps.stop_held(conn, "Autonomous mode is off, or all sending is stopped.")
        return
    items = candidates(conn)
    for entry in apps.list_entries(conn, "status = 'held'"):
        if entry.due_at <= now:
            _finish(conn, entry, items, now)
    for opportunity, found_id, candidate in items:
        if EMAIL.search(candidate.text) and not _handled(conn, candidate, settings.test):
            _consider(conn, opportunity, found_id, candidate, now, save)


def judge(conn, candidate: Candidate, now: datetime, ignore: int | None = None):
    """Return (reasons to stop, draft, review)."""
    import found  # found.py imports a lot, and only this needs it

    resume, search = found.load_resume(conn), found.load_settings(conn)
    applied = apps.already_applied(conn, candidate.company, candidate.role, ignore)
    count = apps.sent_today(conn, now.date(), ignore)
    reasons = reasons_to_stop(candidate, search, now.date(), applied, count)
    if resume is None:
        return [*reasons, "There is no master resume."], None, None
    if reasons:
        return reasons, None, None
    draft = apps.new_draft(candidate.company, candidate.role, candidate.text, resume)
    profile = apps.db.load_profile(conn)
    review = apps.review(
        draft, candidate.company, candidate.role, candidate.text, resume, profile, now
    )
    return [*review.must_fix, *review.to_check], draft, review


def _handled(conn, candidate: Candidate, test: bool) -> bool:
    """True if this job was already dealt with, so it is not made a second time."""
    for entry in apps.same_job(conn, candidate.company, candidate.role):
        if entry.status in ("cancelled", "held", "by_me"):
            return True
        if entry.status in (*apps.MAYBE_SENT, "failed") and entry.test == test:
            return True
    return False


def _consider(conn, opportunity, found_id, candidate: Candidate, now: datetime, save) -> None:
    reasons, draft, review = judge(conn, candidate, now)
    test = apps.load_settings(conn).test
    if not reasons and not gmail.can_send():
        reasons = ["Permission to send is not given yet. See Sending."]
    if not reasons:
        try:
            gmail.own_address()  # before a found job is moved to my list
            opportunity = opportunity or save(conn, found_id)
            name = _name(conn)
            apps.queue(conn, opportunity, draft, review.pdf, name, now, auto=True, test=test)
            return
        except SourceError as error:
            reasons = [str(error)]
    reason = " ".join(reasons)
    earlier = apps.same_job(conn, candidate.company, candidate.role)
    if any(e.status == "blocked" and e.reason == reason for e in earlier):
        return  # the log says so already
    apps.add_entry(
        conn, opportunity and opportunity.id, candidate.company, candidate.role, "blocked", now,
        reason=reason, test=test, auto=True,
    )  # fmt: skip


def _finish(conn, entry, items, now: datetime) -> None:
    """Check everything again after the wait, then send."""
    match = [c for o, _, c in items if o is not None and o.id == entry.opportunity_id]
    reasons, draft, _ = judge(conn, match[0], now, entry.id) if match else (["The job changed."], None, None)
    if not reasons and draft.key() != entry.draft_key:
        reasons = ["The notice or your resume changed while it waited."]
    if reasons:
        with conn:
            conn.execute(
                "UPDATE outbox SET status = 'stopped', reason = ?, finished_at = ? "
                "WHERE id = ? AND status = 'held'",
                (" ".join(reasons), now.isoformat(timespec="seconds"), entry.id),
            )
        return
    apps.deliver(conn, entry.id)


def _name(conn) -> str:
    import found

    return found.load_resume(conn).name

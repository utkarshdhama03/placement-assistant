"""Drafts, sending and the log. Every email leaves through deliver(), nowhere else."""

import hashlib
import json
import re
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta
from email import message_from_bytes, policy
from email.message import EmailMessage
from email.utils import format_datetime, getaddresses

import database as db
import drafting
import gmail
from eligibility import Profile
from facts import check_text
from matching import company_key, title_key
from resume import Resume
from resume_pdf import TooLong, build_pdf, file_name, fits_one_page
from rules import EMAIL, application_address
from sources import SourceError
from tailor import ASKS_CGPA, Content, Project, check_content, choose, shown

HOLD = timedelta(minutes=15)


# Settings


@dataclass(frozen=True)
class SendSettings:
    """The safe values are the defaults, and are used if anything cannot be read."""

    auto: bool = False  # False means "Ask me first"
    test: bool = True  # every email goes only to me
    stopped: bool = False  # the switch that stops all sending


def load_settings(conn) -> SendSettings:
    row = conn.execute("SELECT data FROM document WHERE name = 'sending'").fetchone()
    try:
        data = json.loads(row["data"])
        settings = SendSettings(data["auto"], data["test"], data["stopped"])
    except (TypeError, ValueError, KeyError):
        return SendSettings()
    values = (settings.auto, settings.test, settings.stopped)
    return settings if all(isinstance(v, bool) for v in values) else SendSettings()


def save_settings(conn, settings: SendSettings) -> None:
    """Save, and stop waiting emails, because they were made under the old settings."""
    if settings != load_settings(conn):
        stop_held(conn, "The sending settings were changed.")
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO document (name, data) VALUES ('sending', ?)",
            (json.dumps(asdict(settings)),),
        )


# Drafts


@dataclass(frozen=True)
class Draft:
    content: Content
    recipient: str = ""
    subject: str = ""
    body: str = ""
    questions: tuple[str, ...] = ()
    answers: tuple[str, ...] = ()

    def key(self) -> str:
        """Changes with any edit, so what I approve is exactly what I saw."""
        return hashlib.sha256(_to_json(self).encode()).hexdigest()


def _to_json(draft: Draft) -> str:
    return json.dumps(asdict(draft), sort_keys=True)


def _from_json(text: str) -> Draft:
    data = json.loads(text)
    content = data.pop("content")
    projects = tuple(Project(**p | {"bullets": tuple(p["bullets"])}) for p in content["projects"])
    content = {k: tuple(v) if isinstance(v, list) else v for k, v in content.items()}
    data = {k: tuple(v) if isinstance(v, list) else v for k, v in data.items()}
    return Draft(Content(**content | {"projects": projects}), **data)


def new_draft(company: str, role: str, text: str, resume: Resume) -> Draft:
    """Choose resume lines and fill the fixed template. No AI."""
    content = choose(
        resume, f"{role}\n{text}", True, lambda c: fits_one_page(resume.name, resume.contact, c)
    )
    subject, body = drafting.template(company, role, resume.name, resume.contact, content)
    return Draft(content, application_address(text) or "", subject, body)


def fill_name(draft: Draft, company: str, role: str, text: str, resume: Resume) -> Draft:
    """Add my name and contact details to a draft made before I had saved them."""
    if not resume.name:
        return draft
    if draft == new_draft(company, role, text, replace(resume, name="", contact=())):
        return new_draft(company, role, text, resume)  # I had not edited it
    subject, body = draft.subject.rstrip(), draft.body.rstrip()
    if subject.endswith(" -"):
        subject = f"{subject} {resume.name}"
    if body.endswith("\nRegards,"):
        body = "\n".join([body, resume.name, *resume.contact])
    if (subject, body) == (draft.subject.rstrip(), draft.body.rstrip()):
        return draft
    return replace(draft, subject=subject, body=body)


def save_draft(conn, opportunity_id: int, draft: Draft) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO application (opportunity_id, data, updated_at) VALUES (?, ?, ?)",
            (opportunity_id, _to_json(draft), datetime.now().isoformat(timespec="seconds")),
        )


def load_draft(conn, opportunity_id: int) -> tuple[Draft, datetime] | None:
    row = conn.execute(
        "SELECT * FROM application WHERE opportunity_id = ?", (opportunity_id,)
    ).fetchone()
    return row and (_from_json(row["data"]), datetime.fromisoformat(row["updated_at"]))


def delete_draft(conn, opportunity_id: int) -> None:
    with conn:
        conn.execute("DELETE FROM application WHERE opportunity_id = ?", (opportunity_id,))


@dataclass(frozen=True)
class Review:
    """What is wrong with a draft, and its PDF if it could be made."""

    must_fix: tuple[str, ...]  # stops sending
    to_check: tuple[str, ...]  # stops sending until I tick that I checked it
    pdf: bytes | None


def _about_me(resume: Resume, profile: Profile | None) -> str:
    lines = [resume.text(), resume.name, *resume.contact]
    if profile is not None:
        marks = [f"{m:g}%" for m in (profile.class_10, profile.class_12) if m is not None]
        lines += [f"CGPA {profile.cgpa:g}", str(profile.graduation_year)]
        lines += [f"{profile.active_backlogs} backlogs", *marks, *profile.branches]
    return "\n".join(lines)


def review(draft: Draft, company, role, text: str, resume, profile, made: datetime) -> Review:
    must_fix, pdf = [], None
    if not resume.name or not resume.contact:
        must_fix.append("Add your name and contact details to the resume on the Profile page.")
    must_fix += check_content(draft.content, resume)
    try:
        if resume.name:
            pdf = build_pdf(resume.name, resume.contact, draft.content, made)
    except TooLong as error:
        must_fix.append(str(error))
    if not draft.subject.strip() or not draft.body.strip():
        must_fix.append("The subject and the text cannot be empty.")
    if draft.recipient and not EMAIL.fullmatch(draft.recipient):
        must_fix.append("The recipient must be one email address.")

    notice = f"{company}\n{role}\n{text}"
    mine = _about_me(resume, profile)
    to_check = [f"Email: {p}" for p in check_text(f"{draft.subject}\n{draft.body}", mine, notice)]
    for question, answer in zip(draft.questions, draft.answers):
        to_check += [f"Answer: {p}" for p in check_text(answer, mine, f"{notice}\n{question}")]
    if not draft.content.show_cgpa:
        if ASKS_CGPA.search(text):
            to_check.append("The notice asks for your CGPA, but it is hidden on this resume.")
        if ASKS_CGPA.search(draft.body):
            to_check.append("Your CGPA is hidden on the resume, but the email mentions it.")
    if draft.recipient and draft.recipient.casefold() != application_address(text):
        to_check.append("The notice does not clearly say to apply to this address.")
    return Review(tuple(must_fix), tuple(dict.fromkeys(to_check)), pdf)


# The outbox. One row for each email, and for each one that was not sent.

# ready: approved by me. held: waiting 15 minutes. sending: handed to Gmail just now.
# unknown: Gmail did not answer, so it may have been sent. It is never tried again.
MAYBE_SENT = ("sent", "sending", "unknown")


@dataclass(frozen=True)
class Entry:
    id: int
    opportunity_id: int | None
    company: str
    role: str
    recipient: str
    subject: str
    test: bool
    auto: bool
    status: str
    reason: str
    created_at: datetime
    due_at: datetime | None
    finished_at: datetime | None
    draft_key: str
    has_copy: bool


_COLUMNS = (
    "id, opportunity_id, company, role, recipient, subject, test, auto, status, reason, "
    "created_at, due_at, finished_at, draft_key, raw IS NOT NULL AS has_copy"
)


def _entry(row) -> Entry:
    data = dict(row)
    for name in ("created_at", "due_at", "finished_at"):
        data[name] = data[name] and datetime.fromisoformat(data[name])
    for name in ("test", "auto", "has_copy"):
        data[name] = bool(data[name])
    return Entry(**data)


def list_entries(conn, where: str = "1 = 1", values=(), limit: int = 200) -> list[Entry]:
    rows = conn.execute(
        f"SELECT {_COLUMNS} FROM outbox WHERE {where} ORDER BY id DESC LIMIT ?", (*values, limit)
    )
    return [_entry(row) for row in rows]


def get_entry(conn, entry_id: int) -> Entry | None:
    return next(iter(list_entries(conn, "id = ?", (entry_id,))), None)


def get_copy(conn, entry_id: int) -> EmailMessage | None:
    """Return the exact message that was kept."""
    row = conn.execute("SELECT raw FROM outbox WHERE id = ?", (entry_id,)).fetchone()
    if row is None or row["raw"] is None:
        return None
    return message_from_bytes(row["raw"], policy=policy.default)


def add_entry(conn, opportunity_id, company, role, status, now: datetime, **values) -> int:
    data = {
        "opportunity_id": opportunity_id, "company": company, "role": role, "status": status,
        "created_at": now.isoformat(timespec="seconds"),
    } | values  # fmt: skip
    with conn:
        return conn.execute(
            f"INSERT INTO outbox ({', '.join(data)}) VALUES ({', '.join('?' * len(data))})",
            tuple(data.values()),
        ).lastrowid


def _set(conn, entry_id: int, status: str, reason: str = "") -> None:
    now = datetime.now().isoformat(timespec="seconds")
    with conn:
        conn.execute(
            "UPDATE outbox SET status = ?, reason = ?, finished_at = ? WHERE id = ?",
            (status, reason, now, entry_id),
        )


def same_job(conn, company: str, role: str) -> list[Entry]:
    """Return the log of one role at one company, even if it was saved twice."""
    key = (company_key(company), title_key(role))
    entries = list_entries(conn, limit=100_000)
    return [e for e in entries if (company_key(e.company), title_key(e.role)) == key]


def already_applied(conn, company: str, role: str, ignore: int | None = None) -> bool:
    key = (company_key(company), title_key(role))
    for other in db.list_opportunities(conn):
        if other.stage is not db.Stage.SAVED:
            if (company_key(other.company), title_key(other.role)) == key:
                return True
    return any(
        entry.id != ignore
        and (entry.status == "by_me" or not entry.test and entry.status in (*MAYBE_SENT, "held"))
        for entry in same_job(conn, company, role)
    )


def sent_today(conn, today: date, ignore: int | None = None) -> int:
    """Count today's emails, tests and waiting ones as well."""
    entries = list_entries(conn, "created_at >= ? OR finished_at >= ?", (str(today), str(today)), 1000)
    return sum(e.status in (*MAYBE_SENT, "held") and e.id != ignore for e in entries)


# Making and sending an email


def build_message(own: str, draft: Draft, pdf: bytes, name: str, test: bool, now: datetime) -> bytes:
    """Write the exact email. In test mode it is addressed to me and to nobody else."""
    message = EmailMessage(policy=policy.SMTP)
    message["From"] = own
    message["To"] = own if test else draft.recipient
    message["Subject"] = f"[TEST for {draft.recipient}] {draft.subject}" if test else draft.subject
    message["Date"] = format_datetime(now.astimezone())
    message.set_content(draft.body)
    message.add_attachment(pdf, maintype="application", subtype="pdf", filename=file_name(name))
    return message.as_bytes()


def queue(
    conn, opportunity, draft: Draft, pdf: bytes, name: str, now: datetime, auto: bool, test: bool
) -> int:
    """Put an email in the outbox. An automatic one waits, so that I can cancel it."""
    raw = build_message(gmail.own_address(), draft, pdf, name, test, now)
    due = (now + HOLD).isoformat(timespec="seconds") if auto else None
    return add_entry(
        conn, opportunity.id, opportunity.company, opportunity.role, "held" if auto else "ready",
        now, recipient=draft.recipient, subject=draft.subject, test=test, auto=auto, due_at=due,
        raw=raw, draft_key=draft.key(),
    )  # fmt: skip


def _addresses(raw: bytes) -> list[str]:
    message = message_from_bytes(raw, policy=policy.default)
    headers = [str(v) for h in ("To", "Cc", "Bcc") for v in message.get_all(h, [])]
    return [address.casefold() for _, address in getaddresses(headers)]


def deliver(conn, entry_id: int) -> Entry:
    """Send one email from the outbox, at most once. The only place that sends."""
    try:
        own = gmail.own_address().casefold()
    except SourceError as error:
        with conn:  # an email that was sent or cancelled already keeps its status
            conn.execute(
                "UPDATE outbox SET status = 'failed', reason = ?, finished_at = ? "
                "WHERE id = ? AND status IN ('ready', 'held')",
                (f"Not sent. {error}", datetime.now().isoformat(timespec="seconds"), entry_id),
            )
        return get_entry(conn, entry_id)
    with conn:
        conn.execute("BEGIN IMMEDIATE")  # settings and status cannot change in between
        settings = load_settings(conn)
        row = conn.execute("SELECT * FROM outbox WHERE id = ?", (entry_id,)).fetchone()
        if row is None or row["status"] not in ("ready", "held"):
            return row and get_entry(conn, entry_id)  # sent, cancelled or being sent already
        allowed = own if row["test"] else row["recipient"].casefold()
        problem = ""
        if settings.stopped:
            problem = "All sending is stopped."
        elif settings.test and not row["test"]:
            problem = "Test mode is on, but this email was made for the real recipient."
        elif row["auto"] and not settings.auto:
            problem = "Autonomous mode is off."
        elif _addresses(row["raw"]) != [allowed]:
            problem = "The email is not addressed to the expected person."
        conn.execute(
            "UPDATE outbox SET status = ?, reason = ?, finished_at = ? WHERE id = ?",
            ("stopped" if problem else "sending", problem,
             datetime.now().isoformat(timespec="seconds"), entry_id),
        )  # fmt: skip
    if problem:
        return get_entry(conn, entry_id)
    try:
        gmail.send_email(row["raw"])
    except gmail.NoAnswer as error:
        reason = f"{error} It may have been sent. Check your Sent folder. It is not tried again."
        _set(conn, entry_id, "unknown", reason)
    except SourceError as error:
        _set(conn, entry_id, "failed", f"Not sent. {error}")
    else:
        _set(conn, entry_id, "sent")
        if not row["test"]:
            _move_to_applied(conn, row["opportunity_id"])
    return get_entry(conn, entry_id)


def _move_to_applied(conn, opportunity_id: int | None) -> None:
    opportunity = opportunity_id and db.get_opportunity(conn, opportunity_id)
    if opportunity and opportunity.stage is db.Stage.SAVED:
        db.change_stage(conn, opportunity_id, db.Stage.APPLIED)


def record_applied(conn, opportunity, draft: Draft, pdf: bytes | None, name: str, now) -> None:
    """I applied by myself on a website. Keep a copy of what I had prepared."""
    message = EmailMessage(policy=policy.SMTP)
    message["Subject"] = " ".join(draft.subject.split())
    pairs = zip(draft.questions, draft.answers)
    answers = "\n\n".join(f"{q}\n{a}" for q, a in pairs)
    message.set_content(f"{draft.body}\n\n{answers}".strip())
    if pdf is not None:
        message.add_attachment(pdf, maintype="application", subtype="pdf", filename=file_name(name))
    add_entry(
        conn, opportunity.id, opportunity.company, opportunity.role, "by_me", now,
        subject=draft.subject, test=False, auto=False, raw=message.as_bytes(),
    )  # fmt: skip
    _move_to_applied(conn, opportunity.id)


# Waiting emails


def cancel(conn, entry_id: int) -> bool:
    """My Cancel button. A cancelled email is never made again automatically."""
    with conn:
        return bool(
            conn.execute(
                "UPDATE outbox SET status = 'cancelled', reason = 'You cancelled it.', "
                "finished_at = ? WHERE id = ? AND status = 'held'",
                (datetime.now().isoformat(timespec="seconds"), entry_id),
            ).rowcount
        )


def stop_held(conn, reason: str) -> None:
    with conn:
        conn.execute(
            "UPDATE outbox SET status = 'stopped', reason = ?, finished_at = ? WHERE status = 'held'",
            (reason, datetime.now().isoformat(timespec="seconds")),
        )


def wait_again(conn, now: datetime) -> None:
    """While the app or laptop was off I could not press Cancel, so start the wait again."""
    with conn:
        conn.execute(
            "UPDATE outbox SET due_at = ? WHERE status = 'held'",
            ((now + HOLD).isoformat(timespec="seconds"),),
        )


def after_restart(conn, now: datetime) -> None:
    """Settle what was going on when the app closed. Nothing is sent a second time."""
    wait_again(conn, now)
    with conn:
        conn.execute(
            "UPDATE outbox SET status = 'unknown', reason = 'The app closed while sending. It "
            "may have been sent. Check your Sent folder.' WHERE status = 'sending'"
        )
        conn.execute(
            "UPDATE outbox SET status = 'failed', reason = 'The app closed before sending.' "
            "WHERE status = 'ready'"
        )

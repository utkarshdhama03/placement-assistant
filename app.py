"""The web pages. Each route reads a request, calls other files, returns a page."""

import os
import threading
from collections import Counter
from contextlib import asynccontextmanager, closing
from dataclasses import replace
from datetime import date, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated

import uvicorn
from fastapi import Depends, FastAPI, Form, Path as PathParam, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ValidationError
from starlette.exceptions import HTTPException

import applications as apps
import autopilot
import database as db
import drafting
import found
import gmail
import sources
from changes import as_text, compare
from eligibility import (
    FIELD_LABELS,
    NOT_CRITERIA,
    Flag,
    became_eligible,
    check_all,
    overall,
)
from extraction import CANNOT_CHECK, Extraction, Found, extract
from forms import (
    Notice,
    parse_names,
    parse_notice,
    parse_profile,
    parse_resume_form,
    parse_settings,
)
from matching import criteria_of, is_ai_role, not_suitable, score
from mentions import EMPTY_FIELD, find_mentions
from pdf_text import MAX_BYTES, PdfError, read_pdf
from providers import ExtractionError, ask_model, load_settings
from resume import SECTIONS, Resume, parse_resume, split_skills
from resume_pdf import file_name
from rules import DAILY_LIMIT, Candidate
from skills import compare_skills
from tailor import Content, left_out, projects_from_text, projects_to_text

HERE = Path(__file__).parent
DB_PATH = os.environ.get("PLACEMENT_DB") or HERE / "placement.db"
RESUME_PATH = HERE / "resume.pdf"


@asynccontextmanager
async def search_while_running(app: FastAPI):
    """Search once a day for as long as the app runs."""
    stop = threading.Event()
    threading.Thread(
        target=found.search_daily, args=(lambda: DB_PATH, stop), daemon=True
    ).start()
    threading.Thread(target=send_while_running, args=(stop,), daemon=True).start()
    yield
    stop.set()


app = FastAPI(
    docs_url=None, redoc_url=None, openapi_url=None, lifespan=search_while_running
)
templates = Jinja2Templates(HERE / "templates")
app.mount("/static", StaticFiles(directory=HERE / "static"))


@app.middleware("http")
async def refuse_other_websites(request: Request, call_next):
    """A page on another website must not be able to press my buttons."""
    host = request.headers.get("host", "")
    if host.partition(":")[0] not in ("127.0.0.1", "localhost", "testserver"):
        return Response("This address is not allowed.", 403)
    origin = request.headers.get("origin")
    if request.method == "POST" and origin is not None and origin != f"http://{host}":
        return Response("This request came from another website.", 403)
    return await call_next(request)


def open_db():
    """Open the database for one request. Using `with` closes it afterwards."""
    return closing(db.connect(DB_PATH))


def page(request: Request, name: str, status_code: int = 200, **context):
    return templates.TemplateResponse(request, name, context, status_code=status_code)


def go_to(url: str) -> RedirectResponse:
    """After saving, send the browser to a page, so a refresh cannot save twice."""
    return RedirectResponse(url, status_code=303)


# Error pages


@app.exception_handler(HTTPException)
def show_http_error(request: Request, error: HTTPException):
    return page(request, "error.html", error.status_code, message=error.detail)


@app.exception_handler(RequestValidationError)
def show_bad_request(request: Request, error: RequestValidationError):
    message = "That address or form was not valid."
    return page(request, "error.html", 422, message=message)


# Profile


def profile_values(profile) -> dict:
    if profile is None:
        return {}
    return {
        "cgpa": profile.cgpa,
        "branches": ", ".join(profile.branches),
        "graduation_year": profile.graduation_year,
        "active_backlogs": profile.active_backlogs,
        "class_10": as_text(profile.class_10),
        "class_12": as_text(profile.class_12),
    }


def profile_page(
    request, status_code=200, details=None, resume=None, search=None, **context
):
    """Show my details, resume and settings together.

    A part that was just sent, but not saved, is passed in. The rest is loaded.
    """
    suggested = False
    with open_db() as conn:
        sending = apps.load_settings(conn)
        if details is None:
            details = profile_values(db.load_profile(conn))
        if search is None:
            search = settings_values(found.load_settings(conn))
        if resume is None:
            resume = found.load_resume(conn)
            if resume is not None and not resume.name:
                resume = add_contact(resume)
                suggested = bool(resume.name)
    client_problem = ""
    try:
        has_client = gmail.load_client() is not None
    except sources.SourceError as error:
        has_client, client_problem = False, str(error)
    shown = {"details_errors": {}, "search_errors": {}} | context
    return page(
        request,
        "profile.html",
        status_code,
        details=details,
        search=search,
        resume=resume_values(resume or Resume()),
        has_resume=resume is not None,
        file_exists=resume_file().exists(),
        suggested=suggested,
        gmail_connected=gmail.is_connected(),
        has_client=has_client,
        client_problem=client_problem,
        settings=sending,
        can_send=gmail.can_send(),
        limit=DAILY_LIMIT,
        **shown,
    )


@app.get("/profile")
def show_profile(request: Request, saved: str = ""):
    return profile_page(request, saved=saved)


# Pages that are now part of another one. Old links still work.
@app.get("/found")
def old_found():
    return go_to("/#jobs")


@app.get("/resume")
def old_resume():
    return go_to("/profile#resume")


@app.get("/search-settings")
def show_settings(request: Request, saved: str = ""):
    """The profile page, with the search settings that it leaves out."""
    return profile_page(request, saved=saved, show_search=True)


@app.get("/sending")
def old_sending():
    return go_to("/profile#sending")


@app.post("/profile")
def save_profile(
    request: Request,
    cgpa: str = Form(""),
    branches: str = Form(""),
    graduation_year: str = Form(""),
    active_backlogs: str = Form(""),
    class_10: str = Form(""),
    class_12: str = Form(""),
):
    values = {
        "cgpa": cgpa,
        "branches": branches,
        "graduation_year": graduation_year,
        "active_backlogs": active_backlogs,
        "class_10": class_10,
        "class_12": class_12,
    }
    profile, errors = parse_profile(values)
    if errors:
        return profile_page(request, 422, details=values, details_errors=errors)
    with open_db() as conn:
        db.save_profile(conn, profile)
    return go_to("/profile?saved=details#details")


# Opportunities


def notice_fields(
    original_text: str = Form(""),
    min_cgpa: str = Form(""),
    branches: str = Form(""),
    graduation_years: str = Form(""),
    max_active_backlogs: str = Form(""),
    deadline: str = Form(""),
    pay: str = Form(""),
    skills: str = Form(""),
    min_class_10: str = Form(""),
    min_class_12: str = Form(""),
    other_requirements: str = Form(""),
    other_requirements_met: str = Form(""),
) -> dict[str, str]:
    """Collect the notice fields, which the add and revise forms share."""
    return {
        "original_text": original_text,
        "min_cgpa": min_cgpa,
        "branches": branches,
        "graduation_years": graduation_years,
        "max_active_backlogs": max_active_backlogs,
        "deadline": deadline,
        "pay": pay,
        "skills": skills,
        "min_class_10": min_class_10,
        "min_class_12": min_class_12,
        "other_requirements": other_requirements,
        "other_requirements_met": other_requirements_met,
    }


NoticeFields = Annotated[dict[str, str], Depends(notice_fields)]


def judge(profile, criteria):
    """Return (overall status, checks), or None if I have no profile yet."""
    if profile is None:
        return None
    checks = check_all(profile, criteria)
    return overall(checks), checks


@app.get("/status")
def show_status(request: Request, cgpa: str = ""):
    """My saved jobs with their stages, then the emails."""
    only_unmentioned = cgpa == "not-mentioned"
    with open_db() as conn:
        profile = db.load_profile(conn)
        opportunities = db.list_opportunities(conn)
        found_count = len(found.list_new(conn))
        entries, settings = apps.list_entries(conn), apps.load_settings(conn)
        today = apps.sent_today(conn, date.today())
        links = {o.id: found.links_of(conn, o.id) for o in opportunities}
    counts = Counter(o.stage for o in opportunities)
    due = next(  # the list is in deadline order
        (
            o for o in opportunities if o.stage is db.Stage.SAVED
            and o.latest.deadline and o.latest.deadline >= date.today()
        ),
        None,
    )  # fmt: skip
    if only_unmentioned:
        opportunities = [
            o for o in opportunities if o.latest.criteria.min_cgpa is None
        ]
    return page(
        request,
        "status.html",
        rows=[
            (o, judge(profile, o.latest.criteria), links[o.id]) for o in opportunities
        ],
        has_profile=profile is not None,
        only_unmentioned=only_unmentioned,
        stages=[(stage.value, counts[stage]) for stage in db.Stage],
        next=due,
        found_count=found_count,
        settings=settings,
        held=[e for e in entries if e.status == "held"],
        entries=[e for e in entries if e.status != "held"],
        today=today,
    )


class Note(BaseModel):
    quote: str | None = None
    flag: str | None = None  # must be resolved before the result can be eligible
    info: str | None = None  # only worth knowing


class Notes(BaseModel):
    """What to show beside the fields after extraction.

    The form carries this in a hidden field, so it survives an error.
    """

    fields: dict[str, Note] = {}
    warnings: list[str] = []
    result: db.ModelResult | None = None  # saved with the notice, never edited
    resolved: list[str] = []  # fields I ticked. "notice" stands for the warnings.


def notes_from(found: Extraction, result: db.ModelResult) -> Notes:
    fields = {
        name: Note(quote=item.quote, flag=item.flag)
        for name, item in found
        if isinstance(item, Found)
    }
    return Notes(fields=fields, warnings=found.warnings, result=result)


def notes_from_flags(flags: tuple[Flag, ...]) -> Notes:
    """Bring saved flags back into a form, so a revision does not lose them."""
    notes = Notes()
    for flag in flags:
        if flag.field == "notice":
            notes.warnings.append(flag.message)
        else:
            note = notes.fields.setdefault(flag.field, Note())
            note.flag = f"{note.flag} {flag.message}" if note.flag else flag.message
    return notes


def unresolved_flags(values: dict[str, str], notes: Notes) -> tuple[Flag, ...]:
    """Return the flags to save: the ones not ticked, and words with no field."""
    flags = []
    for name, note in notes.fields.items():
        # Other requirements are saved themselves, so they need no flag as well.
        message = (note.flag or "").replace(CANNOT_CHECK, "").strip()
        if message.endswith(EMPTY_FIELD) and values.get(name, "").strip():
            continue  # it is filled in now
        if message and name not in notes.resolved:
            flags.append(Flag(name, message))
    if "notice" not in notes.resolved:
        flags += [Flag("notice", warning) for warning in notes.warnings]
    handled = {flag.field for flag in flags} | set(notes.resolved)
    for name, message in find_mentions(values["original_text"]).items():
        if values[name].strip() == "" and name not in handled:
            flags.append(Flag(name, message))
    return tuple(flags)


def sent_notes(
    notes: str = Form(""), resolved: Annotated[list[str], Form()] = []
) -> Notes:
    """Read the hidden field and the ticked boxes back from the form."""
    if notes == "":
        return Notes()
    try:
        sent = Notes.model_validate_json(notes)
    except ValidationError:
        # Losing flags could wrongly show "eligible", so leave one in their place.
        sent = Notes(warnings=["The flags could not be read. Check every field."])
    return sent.model_copy(update={"resolved": resolved})


SentNotes = Annotated[Notes, Depends(sent_notes)]


def sent_checked(checked: str = Form("")) -> bool:
    """Read the "I checked every field" box."""
    return checked == "yes"


Checked = Annotated[bool, Depends(sent_checked)]


def add_page(
    request,
    status_code=200,
    values=None,
    errors=None,
    notes=None,
    problem="",
    checked=False,
):
    """Show the add form. problem says why extraction failed."""
    return page(
        request,
        "add.html",
        status_code,
        values=values or {},
        errors=errors or {},
        notes=notes or Notes(),
        problem=problem,
        checked=checked,
        today=date.today(),
        provider=load_settings().provider,
    )


def read_and_extract(
    text: str = Form(""), received: str = Form(""), pdf: UploadFile | None = None
) -> tuple[str, Extraction | None, db.ModelResult | None, str]:
    """Return (notice text, what was found, the model's own answer, problem).

    Nothing is saved here.
    """
    try:
        received_on = date.fromisoformat(received)
    except ValueError:
        return text, None, None, "Enter the date you received the notice."
    try:
        if pdf is not None and pdf.filename:
            if text.strip():
                problem = "Paste the text or choose a PDF, not both."
                return text, None, None, problem
            text = read_pdf(pdf.file.read(MAX_BYTES + 1))
        found, result = ask_about(text, received_on)
    except (PdfError, ExtractionError) as error:
        return text, None, None, f"{error} You can also fill in the form by hand."
    return text, found, result, ""


def ask_about(text: str, received: date) -> tuple[Extraction, db.ModelResult]:
    settings = load_settings()  # once, so the name saved is the model asked
    found = extract(text, received, lambda *args: ask_model(*args, settings))
    return found, db.ModelResult(settings.label, found.raw, received, text)


def found_values(found: Extraction) -> dict[str, str]:
    """Turn what was found into text for the form. None becomes blank."""
    values = {
        name: as_text(item.value) for name, item in found if isinstance(item, Found)
    }
    return values | {"other_requirements": as_lines(found.other_requirements.value)}


def as_lines(items) -> str:
    """Requirements go on separate lines, because they may contain commas."""
    return "\n".join(items or ())


@app.post("/opportunities/extract")
def extract_new(request: Request, result: Annotated[tuple, Depends(read_and_extract)]):
    text, found, answer, problem = result
    values = {"original_text": text}
    if found is None:
        return add_page(request, 422, values=values, problem=problem)
    return add_page(
        request, values=values | found_values(found), notes=notes_from(found, answer)
    )


@app.get("/opportunities/new")
def show_add_form(request: Request):
    return add_page(request)


@app.post("/opportunities/new")
def add_opportunity(
    request: Request,
    notice_values: NoticeFields,
    notes: SentNotes,
    checked: Checked,
    company: str = Form(""),
    role: str = Form(""),
):
    values = {"company": company, "role": role} | notice_values
    names, name_errors = parse_names(values)
    notice, notice_errors = parse_notice(values)
    errors = name_errors | notice_errors
    if errors:
        return add_page(
            request, 422, values=values, errors=errors, notes=notes, checked=checked
        )
    criteria = replace(notice.criteria, flags=unresolved_flags(values, notes))
    with open_db() as conn:
        opportunity_id = db.add_opportunity(
            conn,
            *names,
            notice.original_text,
            criteria,
            notice.deadline,
            notice.pay,
            notice.skills,
            notes.result,
            checked,
        )
    return go_to(f"/opportunities/{opportunity_id}")


# One opportunity

# SQLite cannot hold a larger id, so refuse it before asking the database.
OpportunityId = Annotated[int, PathParam(ge=1, le=2**63 - 1)]


def find(conn, opportunity_id: int) -> db.Opportunity:
    opportunity = db.get_opportunity(conn, opportunity_id)
    if opportunity is None:
        raise HTTPException(404, "There is no opportunity at this address.")
    return opportunity


def saved_values(saved: db.NoticeVersion) -> dict[str, str]:
    """Return the saved criteria, deadline, pay and skills as text for the form."""
    return {
        "min_cgpa": as_text(saved.criteria.min_cgpa),
        "branches": as_text(saved.criteria.branches),
        "graduation_years": as_text(saved.criteria.graduation_years),
        "max_active_backlogs": as_text(saved.criteria.max_active_backlogs),
        "deadline": as_text(saved.deadline),
        "pay": as_text(saved.pay),
        "skills": as_text(saved.skills),
        "min_class_10": as_text(saved.criteria.min_class_10),
        "min_class_12": as_text(saved.criteria.min_class_12),
        "other_requirements": as_lines(saved.criteria.other_requirements),
    }


def detail_page(
    request,
    conn,
    opportunity,
    status_code=200,
    values=None,
    errors=None,
    stage_error="",
    notes=None,
    problem="",
):
    """Build the detail page. values holds what was typed, after a failed save."""
    profile = db.load_profile(conn)
    links = found.links_of(conn, opportunity.id)
    versions = db.list_versions(conn, opportunity.id)
    history = []
    for old, new in zip([None, *versions], versions):
        fields, lines = ([], []) if old is None else compare(old, new)
        history.append(
            {
                "notice": new,
                "result": judge(profile, new.criteria),
                "is_revision": old is not None,
                "fields": fields,
                "lines": lines,
                "newly_eligible": old is not None
                and profile is not None
                and became_eligible(profile, old.criteria, new.criteria),
            }
        )
    return page(
        request,
        "detail.html",
        status_code,
        opportunity=opportunity,
        links=links,
        history=history[::-1],  # newest first
        has_profile=profile is not None,
        stages=list(db.Stage),
        labels=FIELD_LABELS,
        not_criteria=NOT_CRITERIA,
        values=saved_values(opportunity.latest) if values is None else values,
        errors=errors or {},
        stage_error=stage_error,
        notes=notes or notes_from_flags(opportunity.latest.criteria.flags),
        problem=problem,
        today=date.today(),
        provider=load_settings().provider,
    )


@app.get("/opportunities/{opportunity_id}")
def show_opportunity(request: Request, opportunity_id: OpportunityId):
    with open_db() as conn:
        return detail_page(request, conn, find(conn, opportunity_id))


@app.post("/opportunities/{opportunity_id}/versions")
def add_version(
    request: Request,
    opportunity_id: OpportunityId,
    values: NoticeFields,
    notes: SentNotes,
):
    notice, errors = parse_notice(values)
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        if errors:
            return detail_page(
                request, conn, opportunity, 422, values, errors, notes=notes
            )
        db.add_version(
            conn,
            opportunity_id,
            notice.original_text,
            replace(notice.criteria, flags=unresolved_flags(values, notes)),
            notice.deadline,
            notice.pay,
            notice.skills,
            notes.result,
        )
    return go_to(f"/opportunities/{opportunity_id}")


# Correcting my own mistakes in a saved version

VersionNumber = OpportunityId


def find_version(conn, opportunity_id: int, version: int) -> db.NoticeVersion:
    for saved in db.list_versions(conn, opportunity_id):
        if saved.version == version:
            return saved
    raise HTTPException(404, "There is no such version of this notice.")


def saved_notes(saved: db.NoticeVersion) -> Notes:
    """Return the open flags, and tick the word checks I resolved earlier.

    Otherwise saving a correction would raise those word checks again.
    """
    notes = notes_from_flags(saved.criteria.flags)
    values = saved_values(saved)
    for name, message in find_mentions(saved.original_text).items():
        if values[name] == "" and name not in notes.fields:
            notes.fields[name] = Note(flag=message)
            notes.resolved.append(name)
    return notes


def correct_page(request, opportunity, saved, status_code=200, **context):
    return page(
        request,
        "correct.html",
        status_code,
        opportunity=opportunity,
        saved=saved,
        **context,
    )


@app.get("/opportunities/{opportunity_id}/versions/{version}/correct")
def show_correct_form(
    request: Request, opportunity_id: OpportunityId, version: VersionNumber
):
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        saved = find_version(conn, opportunity_id, version)
    values = saved_values(saved) | {
        "original_text": saved.original_text,
        "other_requirements_met": "yes" if saved.criteria.other_requirements_met else "",
    }
    return correct_page(
        request,
        opportunity,
        saved,
        values=values,
        errors={},
        notes=saved_notes(saved),
        checked=bool(saved.checked),
    )


@app.post("/opportunities/{opportunity_id}/versions/{version}/correct")
def correct_version(
    request: Request,
    opportunity_id: OpportunityId,
    version: VersionNumber,
    values: NoticeFields,
    notes: SentNotes,
    checked: Checked,
):
    notice, errors = parse_notice(values)
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        saved = find_version(conn, opportunity_id, version)
        if errors:
            return correct_page(
                request,
                opportunity,
                saved,
                422,
                values=values,
                errors=errors,
                notes=notes,
                checked=checked,
            )
        db.correct_version(
            conn,
            opportunity_id,
            version,
            notice.original_text,
            replace(notice.criteria, flags=unresolved_flags(values, notes)),
            notice.deadline,
            notice.pay,
            notice.skills,
            checked,
        )
    return go_to(f"/opportunities/{opportunity_id}")


def existing_opportunity(opportunity_id: OpportunityId) -> db.Opportunity:
    with open_db() as conn:
        return find(conn, opportunity_id)


@app.post("/opportunities/{opportunity_id}/versions/extract")
def extract_revision(
    request: Request,
    # Listed first so that an unknown address is refused before the slow extraction.
    opportunity: Annotated[db.Opportunity, Depends(existing_opportunity)],
    result: Annotated[tuple, Depends(read_and_extract)],
):
    text, found, answer, problem = result
    values = saved_values(opportunity.latest)
    older = notes_from_flags(opportunity.latest.criteria.flags)
    notes = older
    if found is not None:
        notes = notes_from(found, answer)
        notes.warnings = list(dict.fromkeys(older.warnings + notes.warnings))
        new_values = found_values(found)
        for name, old_value in values.items():
            if new_values[name] != "":
                values[name] = new_values[name]
                continue
            # Nothing new was found, so keep the old value and its open flag.
            note = notes.fields[name]
            kept = f"Kept from version {opportunity.latest.version}."
            if note.flag is None and name in older.fields:
                note.flag = older.fields[name].flag
            elif note.flag is not None and old_value != "":
                note.flag = f"{note.flag} {kept}"
                continue
            if old_value != "":
                note.info = f"This notice does not mention it. {kept}"
    with open_db() as conn:
        return detail_page(
            request,
            conn,
            opportunity,
            422 if found is None else 200,
            values=values | {"original_text": text},
            notes=notes,
            problem=problem,
        )


@app.post("/opportunities/{opportunity_id}/flags/{flag_id}/resolve")
def resolve_flag(opportunity_id: OpportunityId, flag_id: OpportunityId):
    with open_db() as conn:
        find(conn, opportunity_id)
        db.resolve_flag(conn, opportunity_id, flag_id)
    return go_to(f"/opportunities/{opportunity_id}")


@app.post("/opportunities/{opportunity_id}/stage")
def change_stage(
    request: Request, opportunity_id: OpportunityId, stage: str = Form("")
):
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        try:
            new_stage = db.Stage(stage)
        except ValueError:
            message = "Choose a stage from the list."
            return detail_page(request, conn, opportunity, 422, stage_error=message)
        db.change_stage(conn, opportunity_id, new_stage)
    return go_to(f"/opportunities/{opportunity_id}")


@app.get("/opportunities/{opportunity_id}/edit")
def show_edit_form(request: Request, opportunity_id: OpportunityId):
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
    values = {"company": opportunity.company, "role": opportunity.role}
    return page(
        request, "edit.html", opportunity=opportunity, values=values, errors={}
    )


@app.post("/opportunities/{opportunity_id}/edit")
def edit_opportunity(
    request: Request,
    opportunity_id: OpportunityId,
    company: str = Form(""),
    role: str = Form(""),
):
    values = {"company": company, "role": role}
    names, errors = parse_names(values)
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        if errors:
            return page(
                request,
                "edit.html",
                422,
                opportunity=opportunity,
                values=values,
                errors=errors,
            )
        db.rename_opportunity(conn, opportunity_id, *names)
    return go_to(f"/opportunities/{opportunity_id}")


@app.get("/opportunities/{opportunity_id}/delete")
def confirm_delete(request: Request, opportunity_id: OpportunityId):
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        links = found.links_of(conn, opportunity_id)
    return page(request, "delete.html", opportunity=opportunity, links=links)


@app.post("/opportunities/{opportunity_id}/delete")
def delete_opportunity(opportunity_id: OpportunityId, where: str = Form("")):
    """where is "status" if the job should go back to Home."""
    with open_db() as conn:
        find(conn, opportunity_id)
        db.delete_opportunity(conn, opportunity_id, keep_found=where == "status")
    return go_to("/status")


# My master resume


def resume_values(resume: Resume) -> dict[str, str]:
    return {
        "summary": resume.summary,
        "education": as_lines(resume.education),
        "skills": as_text(resume.skills),
        "projects": as_lines(resume.projects),
        "certifications": as_lines(resume.certifications),
        "name": resume.name,
        "contact": as_lines(resume.contact),
    }


def resume_file() -> Path:
    """Return resume.pdf, or the only PDF here with resume in its name."""
    others = list(RESUME_PATH.parent.glob("*[Rr]esume*.pdf"))
    return others[0] if not RESUME_PATH.exists() and len(others) == 1 else RESUME_PATH


def add_contact(resume: Resume) -> Resume:
    """Suggest my name and contact details from the PDF, if I saved none."""
    try:
        with resume_file().open("rb") as file:
            parsed, _ = parse_resume(read_pdf(file.read(MAX_BYTES + 1)))
    except (OSError, PdfError):
        return resume
    return replace(resume, name=parsed.name, contact=parsed.contact)


@app.post("/resume/import")
def import_resume(request: Request):
    """Read resume.pdf into the form. Nothing is saved until I press Save."""
    try:
        with resume_file().open("rb") as file:
            text = read_pdf(file.read(MAX_BYTES + 1))
    except (OSError, PdfError) as error:
        problem = str(error)
        if isinstance(error, OSError):
            problem = f"Put resume.pdf in {RESUME_PATH.parent} and try again."
        return profile_page(request, 422, problem=problem)
    resume, left_out = parse_resume(text)
    return profile_page(request, resume=resume, imported=True, left_out=left_out)


@app.post("/resume")
def save_resume(
    summary: str = Form(""),
    education: str = Form(""),
    skills: str = Form(""),
    projects: str = Form(""),
    certifications: str = Form(""),
    name: str = Form(""),
    contact: str = Form(""),
):
    values = dict(zip(SECTIONS, (summary, education, skills, projects, certifications)))
    values |= {"name": name, "contact": contact}
    with open_db() as conn:
        found.save_resume(conn, parse_resume_form(values))
    return go_to("/profile?saved=resume#resume")


# Search settings


def settings_values(settings) -> dict[str, str]:
    return {
        "roles": as_text(settings.roles),
        "internships_only": "yes" if settings.internships_only else "",
        "locations": as_text(settings.locations),
        "remote": "yes" if settings.remote else "",
        "min_monthly_pay": ""
        if settings.min_monthly_pay is None
        else f"{settings.min_monthly_pay:g}",
        "exclude": as_text(settings.exclude),
        "boards": as_lines(f"{b.company}, {b.address}" for b in settings.boards),
    }


@app.post("/search-settings")
def save_settings(
    request: Request,
    roles: str = Form(""),
    internships_only: str = Form(""),
    locations: str = Form(""),
    remote: str = Form(""),
    min_monthly_pay: str = Form(""),
    exclude: str = Form(""),
    boards: str = Form(""),
):
    values = {
        "roles": roles,
        "internships_only": internships_only,
        "locations": locations,
        "remote": remote,
        "min_monthly_pay": min_monthly_pay,
        "exclude": exclude,
        "boards": boards,
    }
    settings, errors = parse_settings(values)
    with open_db() as conn:
        if settings is not None:
            known = {board.source for board in found.load_settings(conn).boards}
            added = [board for board in settings.boards if board.source not in known]
            if problems := check_boards(added):
                errors = {"boards": problems}
        if errors:
            return profile_page(
                request, 422, search=values, search_errors=errors, show_search=True
            )
        found.save_settings(conn, settings)
    return go_to("/search-settings?saved=search#search")


def check_boards(boards: list[sources.Board]) -> str:
    """Ask each new board for its jobs. Return what is wrong, or nothing."""
    problems = []
    for board in boards:
        try:
            sources.read_board(board)
        except sources.SourceError as error:
            problems.append(str(error))
    return " ".join(problems)


# Gmail


@app.post("/gmail/connect")
def connect_gmail(request: Request):
    """Send me to Google to sign in. Google then comes back to the next address."""
    port = request.url.port or 80
    try:
        address = gmail.start_sign_in(f"http://127.0.0.1:{port}/gmail/callback")
    except sources.SourceError as error:
        raise HTTPException(422, str(error)) from None
    return go_to(address)


@app.get("/gmail/callback")
def finish_gmail(state: str = "", code: str = ""):
    try:
        scope = gmail.finish_sign_in(state, code)
    except sources.SourceError as error:
        raise HTTPException(422, str(error)) from None
    return go_to("/profile#sending" if scope == gmail.SEND_SCOPE else "/profile#alerts")


@app.post("/gmail/disconnect")
def disconnect_gmail():
    try:
        gmail.disconnect()
    except sources.SourceError:
        message = (
            "Gmail is disconnected here, but Google could not be told. You can also "
            "remove the app at https://myaccount.google.com/connections."
        )
        raise HTTPException(502, message) from None
    return go_to("/profile#alerts")


# Found jobs

MOST_SHOWN = 100


@lru_cache(maxsize=500)
def read_pasted(result: db.ModelResult) -> Notice:
    """Check a saved model answer again and turn it into criteria. Asks no model."""
    answer = extract(result.read_text, result.received, lambda *_: result.raw)
    values = {"original_text": result.read_text} | found_values(answer)
    notice, errors = parse_notice(values)
    if errors:
        values |= dict.fromkeys(errors, "")
        notice, _ = parse_notice(values)
    flags = unresolved_flags(values, notes_from(answer, result))
    flags += tuple(Flag(name, "The model's value was not valid. Check it.") for name in errors)
    return replace(notice, criteria=replace(notice.criteria, flags=flags))


def home_page(request: Request, status_code=200, message=""):
    with open_db() as conn:
        profile = db.load_profile(conn)
        resume = found.load_resume(conn)
        settings = found.load_settings(conn)
        jobs = found.list_new(conn)
        last = found.last_search(conn)
        saved_count = len(db.list_opportunities(conn))
        sending = apps.load_settings(conn)
    rows, hidden, reasons = [], [], Counter()
    for item in jobs:
        job = item.job
        if item.pasted is None:
            criteria = criteria_of(job)
        else:
            notice = read_pasted(item.pasted)
            criteria = notice.criteria
            job = replace(
                job, pay=notice.pay or job.pay, deadline=notice.deadline or job.deadline
            )
            item = replace(item, job=job)
        result = judge(profile, criteria)
        matched, missing = [], []
        if resume is not None:
            matched, missing = compare_skills(
                found.skills_text(job), resume.text(), resume.skills
            )
        points = score(
            job, settings, result, matched, missing, date.today(), item.times
        )
        points = (is_ai_role(job), points)  # AI roles first, whatever the points
        why = not_suitable(job, result[1] if result else [])
        if why:
            hidden.append((points, item, [reason for _, reason in why]))
            reasons.update({group for group, _ in why})
        else:
            rows.append((points, item, result, matched, missing))
    rows.sort(key=lambda row: row[0], reverse=True)
    hidden.sort(key=lambda row: row[0], reverse=True)
    return page(
        request,
        "home.html",
        status_code,
        saved_count=saved_count,
        limit=DAILY_LIMIT,
        boards=len(settings.boards),
        sending=sending,
        rows=rows[:MOST_SHOWN],
        total=len(rows),
        hidden=hidden,
        reasons=reasons.most_common(),
        gmail_connected=gmail.is_connected(),
        has_profile=profile is not None,
        has_resume=resume is not None,
        last=last,
        searching=found.is_searching(),
        message=message,
        provider=load_settings().provider,
    )


@app.get("/")
def show_home(request: Request):
    return home_page(request)


@app.post("/found/search")
def search_now(request: Request):
    message = found.start_search(DB_PATH)
    if message:
        return home_page(request, 409, message)
    return go_to("/")


@app.post("/found/{job_id}/save")
def save_found(job_id: OpportunityId):
    with open_db() as conn:
        opportunity_id = save_found_job(conn, job_id)
    if opportunity_id is None:
        raise HTTPException(404, "This job is no longer in the list on Home.")
    return go_to(f"/opportunities/{opportunity_id}")


@app.post("/found/{job_id}/prepare")
def prepare_found(job_id: OpportunityId):
    """Save the job, then open its application."""
    with open_db() as conn:
        opportunity_id = save_found_job(conn, job_id)
    if opportunity_id is None:
        raise HTTPException(404, "This job is no longer in the list on Home.")
    return go_to(f"/opportunities/{opportunity_id}/apply")


def save_found_job(conn, job_id: int) -> int | None:
    """Move a found job to my list, with its pasted description if there is one."""
    item, details = found.get_new(conn, job_id), None
    if item is not None and item.pasted is not None:
        notice = read_pasted(item.pasted)
        details = (
            notice.original_text,
            notice.criteria,
            notice.deadline or item.job.deadline,
            notice.pay or item.job.pay,
            notice.skills,
            item.pasted,
        )
    return found.save_to_list(conn, job_id, details)


@app.post("/found/{job_id}/dismiss")
def dismiss_found(job_id: OpportunityId):
    with open_db() as conn:
        found.dismiss(conn, job_id)
    return go_to("/#jobs")


# Preparing an application


def apply_page(request, conn, opportunity, status_code=200, problem="", message=""):
    resume = found.load_resume(conn)
    if resume is None:
        raise HTTPException(422, "Save your master resume first, on the Profile page.")
    profile, text = db.load_profile(conn), opportunity.latest.original_text
    saved = apps.load_draft(conn, opportunity.id)
    if saved is None:
        draft = apps.new_draft(opportunity.company, opportunity.role, text, resume)
        apps.save_draft(conn, opportunity.id, draft)
        saved = apps.load_draft(conn, opportunity.id)
    filled = apps.fill_name(saved[0], opportunity.company, opportunity.role, text, resume)
    if filled != saved[0]:
        apps.save_draft(conn, opportunity.id, filled)
        saved = apps.load_draft(conn, opportunity.id)
    draft, made = saved
    review = apps.review(
        draft, opportunity.company, opportunity.role, text, resume, profile, made
    )
    log = apps.same_job(conn, opportunity.company, opportunity.role)
    deadline = opportunity.latest.deadline
    notes = list(review.to_check)
    if apps.already_applied(conn, opportunity.company, opportunity.role):
        notes.append("You have already applied for this.")
    if deadline is not None and deadline < date.today():
        notes.append(f"The deadline was {deadline}.")
    item = found.partial_text(conn, opportunity)
    return page(
        request,
        "apply.html",
        status_code,
        opportunity=opportunity,
        links=found.links_of(conn, opportunity.id),
        no_name=not resume.name or not resume.contact,
        from_pdf=resume if resume.name else add_contact(resume),
        partial=item,
        draft=draft,
        projects=projects_to_text(draft.content.projects),
        unused=left_out(draft.content, resume),
        review=review,
        notes=notes,
        result=judge(profile, opportunity.latest.criteria),
        log=log,
        count=len(log),
        settings=apps.load_settings(conn),
        can_send=gmail.can_send(),
        provider=load_settings().provider,
        problem=problem,
        message=message,
    )


@app.get("/opportunities/{opportunity_id}/apply")
def show_application(request: Request, opportunity_id: OpportunityId, done: str = ""):
    messages = {
        "saved": "Saved and checked.",
        "named": "Your name and contact details are saved.",
        "drafted": "The model wrote a draft. Read every sentence before you use it.",
    }
    with open_db() as conn:
        opportunity = find(conn, opportunity_id)
        return apply_page(request, conn, opportunity, message=messages.get(done, ""))


@app.post("/opportunities/{opportunity_id}/apply")
def save_application(
    opportunity_id: OpportunityId,
    summary: str = Form(""),
    education: str = Form(""),
    skills: str = Form(""),
    projects: str = Form(""),
    certifications: str = Form(""),
    show_cgpa: str = Form(""),
    recipient: str = Form(""),
    subject: str = Form(""),
    body: str = Form(""),
    questions: str = Form(""),
    old_question: Annotated[list[str], Form()] = [],
    answer: Annotated[list[str], Form()] = [],
):
    def lines(text: str) -> tuple[str, ...]:
        return tuple(line.strip() for line in text.splitlines() if line.strip())

    content = Content(
        " ".join(summary.split()), lines(education),
        split_skills([skills.replace("\n", ", ")]), projects_from_text(projects),
        lines(certifications), show_cgpa == "yes",
    )  # fmt: skip
    answers = dict(zip(old_question, answer))
    with open_db() as conn:
        find(conn, opportunity_id)
        profile = db.load_profile(conn)
        asked = tuple(dict.fromkeys(lines(questions)))
        draft = apps.Draft(
            content,
            recipient.strip(),
            " ".join(subject.split()),
            body.replace("\r\n", "\n").strip(),
            asked,
            tuple(
                answers[q].replace("\r\n", "\n").strip()
                if q in answers
                else drafting.known_answer(q, profile)
                for q in asked
            ),
        )
        apps.save_draft(conn, opportunity_id, draft)
    return go_to(f"/opportunities/{opportunity_id}/apply?done=saved#ready")


@app.post("/opportunities/{opportunity_id}/apply/contact")
def use_contact_from_pdf(opportunity_id: OpportunityId, name: str = Form(""), contact: str = Form("")):
    """Save the name and contact details that the page showed me, if I have none yet."""
    with open_db() as conn:
        find(conn, opportunity_id)
        resume = found.load_resume(conn)
        if resume is not None and not resume.name and name.strip():
            lines = tuple(line.strip() for line in contact.splitlines() if line.strip())
            found.save_resume(conn, replace(resume, name=" ".join(name.split()), contact=lines))
    return go_to(f"/opportunities/{opportunity_id}/apply?done=named#go")


@app.post("/opportunities/{opportunity_id}/apply/reset")
def reset_application(opportunity_id: OpportunityId):
    with open_db() as conn:
        apps.delete_draft(conn, opportunity_id)
    return go_to(f"/opportunities/{opportunity_id}/apply")


@app.post("/opportunities/{opportunity_id}/apply/draft")
def draft_with_model(request: Request, opportunity_id: OpportunityId):
    """Ask the model for the email and the answers I have not filled in."""
    with open_db() as conn:
        opportunity, resume = find(conn, opportunity_id), found.load_resume(conn)
        saved = apps.load_draft(conn, opportunity_id)
        if resume is None or saved is None:
            return go_to(f"/opportunities/{opportunity_id}/apply")
        old = saved[0]
        settings = load_settings()
        try:
            body, answers = drafting.draft(
                opportunity.latest.original_text, opportunity.company, opportunity.role,
                resume.name, old.content, old.questions, lambda *a: ask_model(*a, settings),
            )  # fmt: skip
        except ExtractionError as error:
            return apply_page(request, conn, opportunity, 422, problem=str(error))
        new = replace(
            old,
            body=drafting.wrap(body, resume.name, resume.contact),
            answers=tuple(mine or theirs for mine, theirs in zip(old.answers, answers)),
        )
        apps.save_draft(conn, opportunity_id, new)
    return go_to(f"/opportunities/{opportunity_id}/apply?done=drafted")


@app.get("/opportunities/{opportunity_id}/apply/resume.pdf")
def show_resume_pdf(opportunity_id: OpportunityId):
    with open_db() as conn:
        find(conn, opportunity_id)
        resume, saved = found.load_resume(conn), apps.load_draft(conn, opportunity_id)
        if resume is None or saved is None:
            raise HTTPException(404, "There is no prepared resume yet.")
        review = apps.review(saved[0], "", "", "", resume, None, saved[1])
    if review.pdf is None:
        raise HTTPException(422, " ".join(review.must_fix))
    return pdf_response(review.pdf, file_name(resume.name))


def pdf_response(data: bytes, name: str) -> Response:
    headers = {"Content-Disposition": f'inline; filename="{name}"', "Cache-Control": "no-store"}
    return Response(data, media_type="application/pdf", headers=headers)


def approved(request, conn, opportunity_id: int, seen: str, count: int, checked: str, sending: bool):
    """Return (opportunity, resume, draft, pdf), or a page that says what is wrong."""
    opportunity, resume = find(conn, opportunity_id), found.load_resume(conn)
    saved = apps.load_draft(conn, opportunity_id)
    if resume is None or saved is None:
        return apply_page(request, conn, opportunity, 422, "There is nothing prepared yet.")
    draft, made = saved
    log = apps.same_job(conn, opportunity.company, opportunity.role)
    if draft.key() != seen or len(log) != count:
        problem = "Something changed since you opened this page. Check it again."
        return apply_page(request, conn, opportunity, 409, problem)
    review = apps.review(
        draft, opportunity.company, opportunity.role, opportunity.latest.original_text,
        resume, db.load_profile(conn), made,
    )  # fmt: skip
    if sending:
        late = opportunity.latest.deadline and opportunity.latest.deadline < date.today()
        applied = apps.already_applied(conn, opportunity.company, opportunity.role)
        problem = ""
        if review.must_fix or review.pdf is None or not draft.recipient:
            problem = "Not sent. Fix what is listed below first."
        elif (review.to_check or late or applied) and checked != "yes":
            problem = "Not sent. Check the points below, then tick the box."
        elif apps.load_settings(conn).stopped:
            problem = "Not sent. All sending is stopped. See Sending."
        if problem:
            return apply_page(request, conn, opportunity, 422, problem)
    return opportunity, resume, draft, review.pdf


@app.post("/opportunities/{opportunity_id}/apply/send")
def approve_and_send(
    request: Request, opportunity_id: OpportunityId, seen: str = Form(""),
    count: int = Form(-1), checked: str = Form(""), mode: str = Form(""),
):  # fmt: skip
    with open_db() as conn:
        # What the button said decides. An old page cannot turn a test into a real email.
        if mode != ("test" if apps.load_settings(conn).test else "real"):
            problem = "Not sent. Test mode changed since you opened this page. Check it again."
            return apply_page(request, conn, find(conn, opportunity_id), 409, problem)
        ready = approved(request, conn, opportunity_id, seen, count, checked, sending=True)
        if isinstance(ready, Response):
            return ready
        opportunity, resume, draft, pdf = ready
        try:
            entry_id = apps.queue(
                conn, opportunity, draft, pdf, resume.name, datetime.now(), auto=False, test=mode == "test"
            )
        except sources.SourceError as error:
            return apply_page(request, conn, opportunity, 422, f"Not sent. {error}")
        apps.deliver(conn, entry_id)
    return go_to(f"/sending/{entry_id}")


@app.post("/opportunities/{opportunity_id}/apply/done")
def i_applied(
    request: Request, opportunity_id: OpportunityId, seen: str = Form(""), count: int = Form(-1)
):
    """I sent it myself on a website. Keep the copy and move the stage."""
    with open_db() as conn:
        ready = approved(request, conn, opportunity_id, seen, count, "", sending=False)
        if isinstance(ready, Response):
            return ready
        opportunity, resume, draft, pdf = ready
        apps.record_applied(conn, opportunity, draft, pdf, resume.name, datetime.now())
    return go_to(f"/opportunities/{opportunity_id}")


# Sending


def list_candidates(conn) -> list[tuple]:
    """Return every saved and found job for autonomous mode, with what is known."""
    profile, items = db.load_profile(conn), []

    def status(criteria):
        result = judge(profile, criteria)
        return result and result[0]

    for o in db.list_opportunities(conn):
        if o.stage is db.Stage.SAVED:
            latest, job = o.latest, found.job_of(conn, o.id)
            items.append((o, None, Candidate(
                o.company, o.role, latest.original_text, status(latest.criteria), latest.criteria,
                latest.deadline, latest.pay, job, found.partial_text(conn, o),
            )))  # fmt: skip
    for item in found.list_new(conn):
        job, criteria = item.job, criteria_of(item.job)
        pay, deadline = job.pay, job.deadline
        if item.pasted is not None:
            notice = read_pasted(item.pasted)
            criteria = notice.criteria
            pay, deadline = notice.pay or pay, notice.deadline or deadline
        items.append((None, item.id, Candidate(
            job.company, job.title, job.description, status(criteria), criteria,
            deadline, pay, job, job.partial,
        )))  # fmt: skip
    return items


def save_for_sending(conn, job_id: int) -> db.Opportunity:
    return db.get_opportunity(conn, save_found_job(conn, job_id))


def send_while_running(stop: threading.Event) -> None:
    """Every 20 seconds, look for emails whose wait is over and for new jobs."""
    with open_db() as conn:
        apps.after_restart(conn, datetime.now())
    last = datetime.now()
    while not stop.wait(20):
        try:
            with open_db() as conn:
                slept, last = datetime.now() - last > timedelta(minutes=3), datetime.now()
                if slept:  # the laptop was asleep
                    apps.wait_again(conn, last)
                autopilot.run_round(conn, datetime.now(), list_candidates, save_for_sending)
        except Exception as error:  # a failed round sends nothing, and the next one retries
            print(f"Autonomous sending: a round failed ({type(error).__name__}).")


@app.post("/sending")
def save_sending(mode: str = Form(""), test: str = Form("")):
    with open_db() as conn:
        old = apps.load_settings(conn)
        apps.save_settings(conn, replace(old, auto=mode == "auto", test=test == "yes"))
    return go_to("/profile?saved=sending#sending")


@app.post("/sending/stop")
def stop_all_sending():
    with open_db() as conn:
        apps.save_settings(conn, replace(apps.load_settings(conn), stopped=True))
    return go_to("/status")


@app.post("/sending/allow")
def allow_sending():
    with open_db() as conn:
        apps.save_settings(conn, replace(apps.load_settings(conn), stopped=False))
    return go_to("/status")


@app.post("/sending/connect")
def connect_sending(request: Request):
    port = request.url.port or 80
    redirect = f"http://127.0.0.1:{port}/gmail/callback"
    try:
        address = gmail.start_sign_in(redirect, gmail.SEND_SCOPE)
    except sources.SourceError as error:
        raise HTTPException(422, str(error)) from None
    return go_to(address)


@app.post("/sending/disconnect")
def disconnect_sending():
    gmail.stop_sending()
    return go_to("/profile#sending")


@app.post("/sending/{entry_id}/cancel")
def cancel_email(entry_id: OpportunityId):
    with open_db() as conn:
        if not apps.cancel(conn, entry_id):
            raise HTTPException(409, "This email is no longer waiting. See the log.")
    return go_to("/status")


@app.get("/sending/{entry_id}")
def show_email(request: Request, entry_id: OpportunityId):
    with open_db() as conn:
        entry, message = apps.get_entry(conn, entry_id), apps.get_copy(conn, entry_id)
    if entry is None:
        raise HTTPException(404, "There is no email at this address.")
    return page(
        request,
        "email.html",
        entry=entry,
        email=message,
        text=message.get_body(("plain",)).get_content() if message else "",
        files=[part.get_filename() for part in message.iter_attachments()] if message else [],
    )


@app.get("/sending/{entry_id}/resume.pdf")
def show_sent_resume(entry_id: OpportunityId):
    with open_db() as conn:
        message = apps.get_copy(conn, entry_id)
    parts = list(message.iter_attachments()) if message else []
    if not parts:
        raise HTTPException(404, "No resume was kept for this.")
    return pdf_response(parts[0].get_content(), parts[0].get_filename())


if __name__ == "__main__":
    # Only this laptop can connect. The access log is off, because the address Google
    # sends me back to holds a one-time sign-in code.
    uvicorn.run(app, host="127.0.0.1", port=8000, access_log=False)

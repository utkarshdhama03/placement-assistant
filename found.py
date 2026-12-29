"""Search every source, and keep what was found apart from my saved list."""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import date, datetime, timedelta

import alerts
import database as db
import gmail
import sources
from matching import (
    SearchSettings,
    company_key,
    criteria_of,
    fits,
    same_place,
    title_key,
)
from resume import Resume
from skills import find_skills
from sources import Board, Job, NotSetUp, RateLimited, SourceError

PAUSE = 1.0  # seconds between two requests to the same service
MIN_GAP = 60  # seconds between two searches
CHECK_EVERY = 600  # seconds between checks whether today's search is due

# Every board here answered and had jobs in India on 2026-12-29.
_BOARDS = [
    ("Razorpay", "greenhouse", "razorpaysoftwareprivatelimited"),
    ("Groww", "greenhouse", "groww"),
    ("InMobi", "greenhouse", "inmobi"),
    ("Glance", "greenhouse", "glance"),
    ("HighRadius", "greenhouse", "highradius"),
    ("Truecaller", "greenhouse", "truecaller"),
    ("HackerRank", "greenhouse", "hackerrank"),
    ("Druva", "greenhouse", "druva"),
    ("Observe.AI", "greenhouse", "observeai"),
    ("Rubrik", "greenhouse", "rubrik"),
    ("MongoDB", "greenhouse", "mongodb"),
    ("Databricks", "greenhouse", "databricks"),
    ("GitLab", "greenhouse", "gitlab"),
    ("Paytm", "lever", "paytm"),
    ("Meesho", "lever", "meesho"),
    ("Hevo Data", "lever", "hevodata"),
    ("Zeta", "lever", "zeta"),
    ("Level AI", "lever", "levelai"),
    ("Mindtickle", "lever", "mindtickle"),
    ("CRED", "lever", "cred"),
    ("FamPay", "lever", "fampay"),
    ("Sarvam AI", "ashby", "sarvam"),
    ("Atlys", "ashby", "atlys"),
    ("Lyzr", "ashby", "lyzr"),
    ("Ema", "ashby", "ema"),
    ("Atlan", "ashby", "atlan"),
    ("Smallest AI", "ashby", "smallest"),
    # These listed internships in India on that day.
    ("SambaNova", "greenhouse", "sambanovasystems"),
    ("CloudSEK", "greenhouse", "cloudsek"),
    ("Tower Research Capital", "greenhouse", "towerresearchcapital"),
    ("CynLr", "ashby", "cynlr"),
    ("Airbound", "ashby", "airbound"),
]
DEFAULTS = SearchSettings(
    roles=(
        "AI", "ML", "Machine learning", "GenAI", "Gen AI", "Generative AI", "LLM",
        "Python", "Backend", "Back end",
    ),
    internships_only=True,
    locations=("India",),
    remote=True,
    min_monthly_pay=None,
    exclude=("Senior", "Sr", "Staff", "Principal", "Lead", "Manager", "Director"),
    boards=tuple(Board(*board) for board in _BOARDS),
)  # fmt: skip


# My resume and settings, one row each


def save_resume(conn, resume: Resume) -> None:
    _save_document(conn, "resume", asdict(resume))


def load_resume(conn) -> Resume | None:
    data = _load_document(conn, "resume")
    if data is None:
        return None
    return Resume(**{k: tuple(v) if isinstance(v, list) else v for k, v in data.items()})


def save_settings(conn, settings: SearchSettings) -> None:
    _save_document(conn, "search_settings", asdict(settings))


def load_settings(conn) -> SearchSettings:
    data = _load_document(conn, "search_settings")
    if data is None:
        return DEFAULTS
    data["boards"] = [Board(**board) for board in data["boards"]]
    return SearchSettings(
        **{k: tuple(v) if isinstance(v, list) else v for k, v in data.items()}
    )


def _save_document(conn, name: str, data: dict) -> None:
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO document (name, data) VALUES (?, ?)",
            (name, json.dumps(data)),
        )


def _load_document(conn, name: str) -> dict | None:
    row = conn.execute("SELECT data FROM document WHERE name = ?", (name,)).fetchone()
    return None if row is None else json.loads(row["data"])


# Found jobs


@dataclass(frozen=True)
class FoundJob:
    id: int
    job: Job
    links: tuple[tuple[str, str], ...]  # (source, address)
    pasted: db.ModelResult | None = None  # the full description I pasted, once read
    times: int = 1  # how often the company posted this role in the last REPEAT_DAYS


REPEAT_DAYS = 14


def _job_to_json(job: Job) -> str:
    return json.dumps(asdict(job), default=date.isoformat)


def _job_from_json(text: str) -> Job:
    data = json.loads(text)
    for name in ("posted", "deadline"):
        data[name] = data[name] and date.fromisoformat(data[name])
    return Job(**data)


def _to_found(conn, row) -> FoundJob:
    links = conn.execute(
        "SELECT source, url FROM found_source WHERE job_id = ? ORDER BY source, posted",
        (row["id"],),
    ).fetchall()
    links = dict(map(tuple, links)).items()  # only the newest post on each site
    job, pasted = _job_from_json(row["data"]), None
    if row["pasted"]:
        data = json.loads(row["pasted"])
        pasted = db.ModelResult(**data | {"received": date.fromisoformat(data["received"])})
        job = replace(job, description=pasted.read_text, partial=False)
    times = _times_posted(conn, row["company_key"], row["title_key"])
    return FoundJob(row["id"], job, tuple(links), pasted, times)


def _times_posted(conn, company: str, title: str) -> int:
    """Count one role's separate postings. Dismissed and saved ones count as well.

    Two sites often list one posting, so the counts of the sites are not added up.
    """
    since = date.today() - timedelta(REPEAT_DAYS)
    row = conn.execute(
        "SELECT COUNT(*) AS times FROM found_source AS s JOIN found_job AS j ON j.id = s.job_id "
        "WHERE j.company_key = ? AND j.title_key = ? AND s.posted >= ? "
        "GROUP BY s.source ORDER BY times DESC",
        (company, title, since.isoformat()),
    ).fetchone()
    return row["times"] if row else 1


def get_new(conn, job_id: int) -> FoundJob | None:
    row = conn.execute(
        "SELECT * FROM found_job WHERE id = ? AND status = 'new'", (job_id,)
    ).fetchone()
    return row and _to_found(conn, row)


def add_description(conn, job_id: int, result: db.ModelResult) -> None:
    """Keep the text I pasted and what the model answered. A later one replaces it."""
    with conn:
        conn.execute(
            "UPDATE found_job SET pasted = ? WHERE id = ? AND status = 'new'",
            (json.dumps(asdict(result), default=date.isoformat), job_id),
        )


def list_new(conn) -> list[FoundJob]:
    rows = conn.execute("SELECT * FROM found_job WHERE status = 'new' ORDER BY id")
    return [_to_found(conn, row) for row in rows.fetchall()]


def links_of(conn, opportunity_id: int) -> tuple[tuple[str, str], ...]:
    """Return where a saved opportunity was found, or nothing if I added it."""
    rows = conn.execute(
        "SELECT * FROM found_job WHERE opportunity_id = ?", (opportunity_id,)
    ).fetchall()
    return tuple(link for row in rows for link in _to_found(conn, row).links)


def job_of(conn, opportunity_id: int) -> Job | None:
    """Return the found job that a saved opportunity came from."""
    row = conn.execute(
        "SELECT * FROM found_job WHERE opportunity_id = ?", (opportunity_id,)
    ).fetchone()
    return row and _job_from_json(row["data"])


def partial_text(conn, opportunity) -> bool:
    """True if I saved it from a source that gives only part of the description."""
    job = job_of(conn, opportunity.id)
    text = opportunity.latest.original_text
    return bool(job and job.partial and text.strip() == job.description.strip())


def dismiss(conn, job_id: int) -> None:
    with conn:
        conn.execute(
            "UPDATE found_job SET status = 'dismissed' WHERE id = ? AND status = 'new'",
            (job_id,),
        )


def save_to_list(conn, job_id: int, notice: tuple | None = None) -> int | None:
    """Move a found job to my saved list. Return its opportunity id.

    notice is (text, criteria, deadline, pay, skills, model result) if I pasted the
    full description.

    Pressing Save twice must not save it twice, so claim the job first.
    """
    with conn:
        claimed = conn.execute(
            "UPDATE found_job SET status = 'saved' WHERE id = ? AND status = 'new'",
            (job_id,),
        ).rowcount
    row = conn.execute("SELECT * FROM found_job WHERE id = ?", (job_id,)).fetchone()
    if row is None:
        return None
    if not claimed:
        return row["opportunity_id"]
    job = _job_from_json(row["data"])
    notice = notice or (job.description, criteria_of(job), job.deadline, job.pay)
    opportunity_id = db.add_opportunity(conn, job.company, job.title, *notice)
    with conn:
        conn.execute(
            "UPDATE found_job SET opportunity_id = ? WHERE id = ?", (opportunity_id, job_id)
        )
    return opportunity_id


def store(conn, source: str, jobs: list[Job]) -> None:
    """Record everything one source returned that fits my search.

    New jobs the source no longer returns are removed. Saved and dismissed jobs are
    always remembered, so they never come back.
    """
    with conn:
        listed = {job.source_id for job in jobs}
        for job in jobs:
            known = conn.execute(
                "SELECT j.* FROM found_job AS j JOIN found_source AS s ON s.job_id = j.id "
                "WHERE s.source = ? AND s.source_id = ?",
                (source, job.source_id),
            ).fetchone()
            row = known or _same_job(conn, job, listed)
            if row is None:
                job_id = conn.execute(
                    "INSERT INTO found_job (company_key, title_key, status, data) "
                    "VALUES (?, ?, 'new', ?)",
                    (company_key(job.company), title_key(job.title), _job_to_json(job)),
                ).lastrowid
            else:
                job_id, older = row["id"], _job_from_json(row["data"])
                # Never replace a full description with part of one.
                best = older if job.partial and not older.partial else job
                if job.partial and older.partial and older.posted and job.posted:
                    best = max(job, older, key=lambda j: j.posted)  # the newest post
                if best.pay is None:
                    known_pay = job if job.pay else older
                    best = replace(
                        best, pay=known_pay.pay, monthly_pay=known_pay.monthly_pay
                    )
                if best.duration is None:
                    best = replace(best, duration=job.duration or older.duration)
                conn.execute(
                    "UPDATE found_job SET data = ? WHERE id = ?",
                    (_job_to_json(best), job_id),
                )
            conn.execute(
                "INSERT OR REPLACE INTO found_source (source, source_id, job_id, url, posted) "
                "VALUES (?, ?, ?, ?, ?)",
                (source, job.source_id, job_id, job.url, job.posted and job.posted.isoformat()),
            )
        _forget(conn, source, listed)


def _same_job(conn, job: Job, listed: set[str]):
    """Find the same job from another source, or an earlier copy of it."""
    rows = conn.execute(
        "SELECT * FROM found_job WHERE company_key = ? AND title_key = ? ORDER BY id",
        (company_key(job.company), title_key(job.title)),
    ).fetchall()
    for row in rows:
        if not same_place(job.location, _job_from_json(row["data"]).location):
            continue
        # A company can list two openings with one title. Both are on its board at
        # once, so they stay separate. Other sources often repeat a single job.
        twins = conn.execute(
            "SELECT source_id FROM found_source WHERE job_id = ? AND source = ?",
            (row["id"], job.source),
        )
        on_board = job.source.split(":")[0] in sources.BOARD_NAMES
        separate = on_board and any(t["source_id"] in listed for t in twins)
        if row["status"] == "dismissed" or not separate:
            return row
    return None


def _forget(conn, source: str, listed: set[str]) -> None:
    """Remove new jobs that this source no longer returns."""
    rows = conn.execute(
        "SELECT s.source_id FROM found_source AS s JOIN found_job AS j ON j.id = s.job_id "
        "WHERE s.source = ? AND j.status = 'new'",
        (source,),
    ).fetchall()
    conn.executemany(
        "DELETE FROM found_source WHERE source = ? AND source_id = ?",
        [(source, r["source_id"]) for r in rows if r["source_id"] not in listed],
    )
    conn.execute(
        "DELETE FROM found_job WHERE status = 'new' "
        "AND id NOT IN (SELECT job_id FROM found_source)"
    )


# Searching


@dataclass(frozen=True)
class SourceResult:
    name: str
    read: int = 0  # jobs the source returned
    kept: int = 0  # jobs that fit my search
    not_internships: int = 0  # jobs left out only for that reason
    problem: str = ""
    skipped: bool = False  # not set up, which is not a failure
    note: str = ""  # it was read, but I should know something


@dataclass(frozen=True)
class SearchRun:
    started_at: datetime
    finished_at: datetime | None
    results: tuple[SourceResult, ...]


def last_search(conn) -> SearchRun | None:
    row = conn.execute("SELECT * FROM search_run ORDER BY id DESC LIMIT 1").fetchone()
    if row is None:
        return None
    finished = row["finished_at"]
    return SearchRun(
        datetime.fromisoformat(row["started_at"]),
        finished and datetime.fromisoformat(finished),
        tuple(SourceResult(**result) for result in json.loads(row["results"])),
    )


def _plan(settings: SearchSettings) -> dict[str, list]:
    """Group the requests by service: (name, source, function that reads it).

    Each function returns the jobs and a note, which is usually empty.
    """
    searches = sources.adzuna_searches(settings.roles, settings.internships_only)

    def read_adzuna():
        jobs = {}
        for number, search in enumerate(searches):
            if number:
                time.sleep(PAUSE)
            jobs |= {job.source_id: job for job in sources.read_adzuna(search)}
        return list(jobs.values()), ""

    plan = {}
    if sources.adzuna_enabled():
        plan["adzuna"] = [("Adzuna", "adzuna", read_adzuna)]
    if gmail.is_connected():
        plan["gmail"] = [
            (f"{site.name} alerts", f"gmail:{site.key}", lambda site=site: alerts.read_alerts(site))
            for site in alerts.SITES
        ]
    for board in settings.boards:
        plan.setdefault(board.kind, []).append(
            (
                board.company,
                board.source,
                lambda board=board: (sources.read_board(board), ""),
            )
        )
    return plan


def _read_service(tasks: list) -> list[tuple[str, str, list[Job], SourceResult]]:
    """Read one service's sources in turn. No error leaves this function."""
    results, limited = [], ""
    for number, (name, source, read) in enumerate(tasks):
        jobs, note, problem, skipped = [], "", limited, False
        if not limited:
            if number:
                time.sleep(PAUSE)
            try:
                jobs, note = read()
            except NotSetUp as error:
                problem, skipped = str(error), True
            except RateLimited as error:
                problem = limited = str(error)
            except SourceError as error:
                problem = str(error)
            except Exception as error:  # one bad source must not stop the others
                problem = f"{name} failed unexpectedly ({type(error).__name__})."
        result = SourceResult(name, len(jobs), problem=problem, skipped=skipped, note=note)
        results.append((name, source, jobs, result))
    return results


def run_search(path) -> SearchRun:
    """Search every source and store what fits. Returns what happened."""
    with closing(db.connect(path)) as conn:
        settings = load_settings(conn)
        with conn:
            run_id = conn.execute(
                "INSERT INTO search_run (started_at, results) VALUES (?, '[]')",
                (datetime.now().isoformat(timespec="seconds"),),
            ).lastrowid
        plan, results = _plan(settings), []
        with ThreadPoolExecutor(max(1, len(plan))) as pool:  # one worker for each service
            for done in as_completed(pool.submit(_read_service, t) for t in plan.values()):
                for _, source, jobs, result in done.result():
                    if not result.problem:
                        fitting = [job for job in jobs if fits(job, settings)]
                        kept = [
                            job
                            for job in fitting
                            if job.internship or not settings.internships_only
                        ]
                        store(conn, source, kept)
                        result = replace(
                            result,
                            kept=len(kept),
                            not_internships=len(fitting) - len(kept),
                        )
                    results.append(result)
        _forget_removed(conn, plan)
        with conn:
            conn.execute(
                "UPDATE search_run SET finished_at = ?, results = ? WHERE id = ?",
                (
                    datetime.now().isoformat(timespec="seconds"),
                    json.dumps([asdict(result) for result in results]),
                    run_id,
                ),
            )
        return last_search(conn)


def _forget_removed(conn, plan: dict[str, list]) -> None:
    """Remove new jobs of sources I turned off or took off the list."""
    current = {source for tasks in plan.values() for _, source, _ in tasks}
    rows = conn.execute("SELECT DISTINCT source FROM found_source").fetchall()
    with conn:
        for row in rows:
            if row["source"] not in current:
                _forget(conn, row["source"], set())


_running = threading.Lock()


def is_searching() -> bool:
    return _running.locked()


def start_search(path) -> str:
    """Start a search in the background. Return a message if it cannot start."""
    if not _running.acquire(blocking=False):
        return "A search is already running."
    try:
        with closing(db.connect(path)) as conn:
            last = last_search(conn)
        if last and (datetime.now() - last.started_at).total_seconds() < MIN_GAP:
            _running.release()
            return "The last search was less than a minute ago. Try again shortly."
        threading.Thread(target=_search_and_release, args=(path,), daemon=True).start()
    except BaseException:
        _running.release()
        raise
    return ""


def prepare(path) -> None:
    """Read the descriptions now, so that the Found page opens quickly."""
    with closing(db.connect(path)) as conn:
        for item in list_new(conn):
            criteria_of(item.job)
            find_skills(skills_text(item.job))


def skills_text(job: Job) -> str:
    return f"{job.title}\n{job.description}"


def _search_and_release(path) -> None:
    try:
        run_search(path)
        prepare(path)
    finally:
        _running.release()


def is_due(conn, today: date) -> bool:
    """One automatic search a day. A search I started myself today also counts.

    A search that was cut off, or could read nothing, such as while offline, does not.
    """
    last = last_search(conn)
    if last is None or last.started_at.date() < today or last.finished_at is None:
        return True
    return all(result.problem for result in last.results)


def search_daily(get_path, stop: threading.Event) -> None:
    """Run until the app stops, and search once on each day."""
    while not stop.is_set():
        try:
            path = get_path()
            with closing(db.connect(path)) as conn:
                due = is_due(conn, date.today())
            if due:
                start_search(path)
            else:
                prepare(path)
        except Exception as error:  # try again at the next check
            print(f"The daily search could not start ({type(error).__name__}).")
        stop.wait(CHECK_EVERY)

import re
import threading
from contextlib import closing
from dataclasses import replace
from datetime import date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

import alerts
import app as web
import database as db
import found
import gmail
import sources
from eligibility import Profile
from resume import Resume
from sources import Board, Job, RateLimited, SourceError
from test_app import ANSWER, PASTED, model  # noqa: F401  (a fixture)
from test_pdf_text import make_pdf

ACME = Board("Acme", "lever", "acme")
OTHER = Board("Other", "lever", "other")
SETTINGS = replace(found.DEFAULTS, boards=(ACME, OTHER))
JOB = Job(
    ACME.source, "1", "Acme", "Python Intern", "Bengaluru, India",
    "7 CGPA, 2028 batch. Python and Docker.", "https://jobs.lever.co/acme/1",
    internship=True,
)  # fmt: skip
ADZUNA = replace(
    JOB,
    source="adzuna",
    source_id="99",
    company="Acme Pvt Ltd",
    description="7 CGPA…",
    url="https://www.adzuna.in/land/ad/99",
    partial=True,
    pay="Rs 1",
)


@pytest.fixture(autouse=True)
def path(tmp_path, monkeypatch):
    path = tmp_path / "test.db"
    monkeypatch.setattr(web, "DB_PATH", path)
    monkeypatch.setattr(web, "RESUME_PATH", tmp_path / "resume.pdf")
    monkeypatch.setattr(found, "PAUSE", 0)
    return path


@pytest.fixture
def conn(path):
    with closing(db.connect(path)) as conn:
        yield conn


@pytest.fixture
def client():
    return TestClient(web.app)


@pytest.fixture
def boards(monkeypatch, conn):
    """Fake boards: a list of jobs, or an error, for each source."""
    found.save_settings(conn, SETTINGS)
    replies = {ACME.source: [JOB], OTHER.source: []}

    def read(board):
        if isinstance(replies[board.source], Exception):
            raise replies[board.source]
        return replies[board.source]

    monkeypatch.setattr(sources, "read_board", read)
    return replies


def titles(conn):
    return [item.job.title for item in found.list_new(conn)]


# Storing


def test_the_same_job_from_two_sources_is_shown_once_with_both_links(conn):
    for order in ([JOB], [ADZUNA]), ([ADZUNA], [JOB]):
        for jobs in order:
            found.store(conn, jobs[0].source, jobs)
        [item] = found.list_new(conn)
        assert [source for source, _ in item.links] == ["adzuna", ACME.source]
        assert not item.job.partial  # the full description wins, in either order
        assert item.job.pay == "Rs 1"  # and the pay is kept
        found.store(conn, ACME.source, [])
        found.store(conn, "adzuna", [])
        assert found.list_new(conn) == []


def test_two_openings_on_one_board_and_other_cities_stay_separate(conn):
    twin = replace(JOB, source_id="2")
    pune = replace(ADZUNA, location="Pune, India")
    found.store(conn, ACME.source, [JOB, twin])
    found.store(conn, "adzuna", [pune])
    assert len(found.list_new(conn)) == 3


def test_a_dismissed_job_never_returns(conn):
    found.store(conn, ACME.source, [JOB])
    found.dismiss(conn, found.list_new(conn)[0].id)
    found.store(conn, ACME.source, [JOB])  # the same posting
    found.store(conn, "adzuna", [ADZUNA])  # the same job somewhere else
    found.store(conn, ACME.source, [])  # taken down
    found.store(conn, ACME.source, [replace(JOB, source_id="5")])  # posted again
    assert found.list_new(conn) == []


def test_closed_jobs_disappear_but_only_from_the_source_that_was_read(conn):
    found.store(conn, ACME.source, [JOB])
    found.store(conn, OTHER.source, [])
    assert titles(conn) == ["Python Intern"]
    found.store(conn, ACME.source, [])
    assert titles(conn) == []


def test_saving_moves_the_job_once_and_deleting_it_does_not_bring_it_back(conn):
    found.store(conn, "adzuna", [replace(ADZUNA, deadline=date(2027, 2, 1))])
    [item] = found.list_new(conn)
    first = found.save_to_list(conn, item.id)
    assert found.save_to_list(conn, item.id) == first
    [saved] = db.list_opportunities(conn)
    assert (saved.company, saved.role) == ("Acme Pvt Ltd", "Python Intern")
    assert saved.latest.deadline == date(2027, 2, 1)
    assert "only part" in saved.latest.criteria.flags[0].message
    assert found.links_of(conn, first) == (("adzuna", ADZUNA.url),)
    db.delete_opportunity(conn, first)
    found.store(conn, "adzuna", [ADZUNA])
    assert found.list_new(conn) == []
    assert found.save_to_list(conn, 999) is None


def test_settings_and_resume_survive(conn):
    assert found.load_settings(conn) == found.DEFAULTS
    changed = replace(SETTINGS, min_monthly_pay=15000, remote=False)
    found.save_settings(conn, changed)
    assert found.load_settings(conn) == changed
    assert found.load_resume(conn) is None
    resume = Resume("Me", ("B.Tech",), ("Python",), (), ())
    found.save_resume(conn, resume)
    assert found.load_resume(conn) == resume


# Searching


def test_one_failing_source_does_not_stop_the_others(path, conn, boards):
    for problem in (SourceError("Broken."), ValueError("secret detail")):
        boards[OTHER.source] = problem
        run = found.run_search(path)
        results = {result.name: result for result in run.results}
        assert results["Acme"].kept == 1
        assert results["Other"].problem and "secret" not in results["Other"].problem
        assert "Adzuna" not in results  # off by default
        assert run.finished_at is not None
        assert titles(conn) == ["Python Intern"]


def test_a_failing_source_keeps_its_earlier_jobs(path, conn, boards):
    found.run_search(path)
    boards[ACME.source] = SourceError("Broken.")
    found.run_search(path)
    assert titles(conn) == ["Python Intern"]


def test_a_rate_limit_stops_only_that_service(path, boards, monkeypatch):
    boards[ACME.source] = RateLimited("Slow down.")
    boards[OTHER.source] = AssertionError("must not be asked")
    monkeypatch.setattr(sources, "adzuna_enabled", lambda: True)
    monkeypatch.setattr(sources, "read_adzuna", lambda search: [ADZUNA])
    results = {result.name: result for result in found.run_search(path).results}
    assert results["Acme"].problem == results["Other"].problem == "Slow down."
    assert results["Adzuna"].kept == 1


def test_only_fitting_jobs_are_kept_and_the_rest_are_counted(path, conn, boards):
    boards[ACME.source] = [
        JOB,
        replace(JOB, source_id="2", title="Python Developer", internship=False),
        replace(JOB, source_id="3", title="Sales Intern"),
    ]
    [acme] = [r for r in found.run_search(path).results if r.name == "Acme"]
    assert (acme.read, acme.kept, acme.not_internships) == (3, 1, 1)
    assert titles(conn) == ["Python Intern"]


def test_removing_a_company_removes_its_new_jobs(path, conn, boards):
    found.run_search(path)
    found.save_settings(conn, replace(SETTINGS, boards=(OTHER,)))
    found.run_search(path)
    assert titles(conn) == []


def test_gmail_alerts_join_the_search_only_when_connected(path, conn, boards, monkeypatch):
    alert = replace(ADZUNA, source="gmail:linkedin", url="https://www.linkedin.com/jobs/view/99/")

    def read(site):
        if site.key == "naukri":
            raise SourceError("Naukri: not read.")
        return ([alert], "LinkedIn: 1 jobs were left out.") if site.key == "linkedin" else ([], "")

    monkeypatch.setattr(alerts, "read_alerts", read)
    assert not any("alerts" in r.name for r in found.run_search(path).results)
    monkeypatch.setattr(gmail, "is_connected", lambda: True)
    results = {r.name: r for r in found.run_search(path).results}
    assert results["LinkedIn alerts"].kept == 1 and results["LinkedIn alerts"].note
    assert results["Naukri alerts"].problem == "Naukri: not read."
    [item] = found.list_new(conn)  # one job, from the board and the alert
    assert {source for source, _ in item.links} == {ACME.source, "gmail:linkedin"}
    text = TestClient(web.app).get("/").text
    assert "Open the job on LinkedIn</a>, from a job alert email" in text
    assert "1 jobs were left out" in text


def test_one_automatic_search_a_day(path, conn, boards):
    today = date.today()
    assert found.is_due(conn, today)
    found.run_search(path)
    assert not found.is_due(conn, today)
    assert found.is_due(conn, today + timedelta(days=1))
    conn.execute("UPDATE search_run SET finished_at = NULL")
    assert found.is_due(conn, today)  # it was cut off


def test_a_search_that_read_nothing_is_tried_again(path, conn, boards):
    boards[ACME.source] = boards[OTHER.source] = SourceError("Offline.")
    found.run_search(path)
    assert found.is_due(conn, date.today())


def test_the_daily_search_starts_and_stops(path, monkeypatch):
    stop, started = threading.Event(), []

    def start(where):
        started.append(where)
        stop.set()

    monkeypatch.setattr(found, "start_search", start)
    found.search_daily(lambda: path, stop)
    assert started == [path]


# Pages


def test_found_page_shows_matches_and_saves(client, conn, boards, path):
    text = client.get("/").text
    assert "Nothing found yet" in text and "Import your resume" in text
    db.save_profile(conn, Profile(7.5, ("CSE",), 2028, 0))
    found.save_resume(conn, Resume(skills=("Python",)))
    boards[ACME.source] = [JOB, replace(JOB, source_id="2", title="Python <b>", description="")]
    found.run_search(path)
    text = client.get("/").text
    assert "Your skills that match: Python<br>" in text
    assert "Missing from your resume: Docker" in text
    assert text.index("Python Intern") < text.index("Python &lt;b&gt;")  # best first
    assert client.get("/status").text.count("Python Intern") == 0  # not in my saved list
    job_id = re.search(r"/found/(\d+)/save", text)[1]
    page = client.post(f"/found/{job_id}/save")
    assert page.url.path == "/opportunities/1"
    assert JOB.url in page.text
    assert f"/found/{job_id}/save" not in client.get("/").text


def alert_jobs(*days, **changes):
    """One role posted again and again, each time with a new id."""
    return [
        replace(ADZUNA, source="gmail:linkedin", source_id=f"{n}", posted=date.today() - timedelta(day),
                url=f"https://www.linkedin.com/jobs/view/{n}/", **changes)
        for n, day in enumerate(days)
    ]  # fmt: skip


def test_repeated_posts_are_counted_and_ranked_lower(client, conn):
    found.store(conn, "gmail:linkedin", alert_jobs(0, 3, 14, 15))
    once = replace(JOB, title="Python Developer Intern", posted=date.today())
    found.store(conn, ACME.source, [once])
    [repeated, single] = found.list_new(conn)
    assert (repeated.times, single.times) == (3, 1)  # 15 days ago is too old
    assert repeated.job.posted == date.today()
    assert repeated.links == (("gmail:linkedin", "https://www.linkedin.com/jobs/view/0/"),)
    text = client.get("/").text
    assert text.count("Posted 3 times in the last 14 days") == 1
    assert text.index("Python Developer Intern") < text.index("Posted 3 times")


def test_one_posting_on_two_sites_is_not_a_repeat(conn):
    today = date.today()
    found.store(conn, "gmail:linkedin", alert_jobs(0))
    found.store(conn, ACME.source, [replace(JOB, posted=today)])
    assert [item.times for item in found.list_new(conn)] == [1]


def test_ai_roles_come_first_then_newer_ones(client, conn):
    today = date.today()
    found.store(conn, ACME.source, [
        replace(JOB, source_id="1", title="Python Intern new", posted=today),
        replace(JOB, source_id="2", title="LLM Intern old", posted=today - timedelta(9)),
        replace(JOB, source_id="3", title="GenAI Intern new", posted=today),
        replace(JOB, source_id="4", title="Backend Intern old", posted=today - timedelta(9)),
    ])  # fmt: skip
    titles = re.findall(r"</span>\s*<h2>(.*?)</h2>", client.get("/").text)
    assert titles == ["GenAI Intern new", "LLM Intern old", "Python Intern new", "Backend Intern old"]


def test_a_pasted_description_is_read_and_judged_again(client, conn, model):  # noqa: F811
    db.save_profile(conn, Profile(6.0, ("CSE",), 2028, 0))
    found.store(conn, "gmail:linkedin", alert_jobs(0, duration="3 months"))
    [item] = found.list_new(conn)
    before = client.get("/").text
    assert "Paste full description" not in before and "Duration: 3 months" in before
    assert "Not suitable for you" not in before  # an alert says too little to decide
    found.add_description(conn, item.id, web.ask_about(PASTED["text"], date.today())[1])
    after = client.get("/").text
    assert "Not suitable for you" in after and "Need a higher CGPA: 1" in after
    found.store(conn, "gmail:linkedin", alert_jobs(0))  # the next search keeps it
    assert found.list_new(conn)[0].job.description == PASTED["text"]
    client.post(f"/found/{item.id}/save")
    saved = db.get_opportunity(conn, 1).latest
    assert saved.criteria.min_cgpa == 6.5 and saved.original_text == PASTED["text"]
    assert saved.can_be_measured


def test_unsuitable_jobs_are_folded_away_with_reasons(client, conn):
    senior = replace(JOB, source_id="2", title="ML Intern", description="3+ years of experience")
    strict = replace(JOB, source_id="3", title="AI Intern", description="9 CGPA")
    found.store(conn, ACME.source, [JOB, senior, strict])
    text = client.get("/").text  # no profile yet, so only the years can decide
    assert "1 job is hidden" in text
    db.save_profile(conn, Profile(7.5, ("CSE",), 2028, 0))
    shown, hidden = client.get("/").text.split("Not suitable for you</h2>")
    assert "Python Intern" in shown and "ML Intern" not in shown and "AI Intern" not in shown
    counts, jobs = hidden.split("Find jobs <sup")[0].split("<details>")  # the counts show without opening it
    assert "2 jobs are hidden" in counts and "AI Intern" not in counts and "AI Intern" in jobs
    assert "Ask for 2 or more years of experience: 1" in counts
    assert "Need a higher CGPA: 1" in counts
    assert "3+ years of experience" in hidden and hidden.count("Save anyway") == 2


def test_adzuna_is_not_mentioned_while_it_is_off(client, conn, boards, path):
    found.run_search(path)
    for page in ("/", "/search-settings"):
        assert "Adzuna" not in client.get(page).text


def test_adzuna_jobs_carry_its_name_and_say_they_are_partial(client, conn, path):
    db.save_profile(conn, Profile(7.5, ("CSE",), 2028, 0))
    found.store(conn, "adzuna", [ADZUNA])
    text = client.get("/").text
    assert 'class="adzuna" href="https://www.adzuna.in"' in text
    assert "min-width: 116px; min-height: 23px" in client.get("/static/style.css").text
    assert ADZUNA.url in text
    assert "Only part of the description" in text
    assert 'status-unclear">unclear<' in text


def test_dismiss_and_unknown_jobs(client, conn):
    found.store(conn, ACME.source, [JOB])
    page = client.post(f"/found/{found.list_new(conn)[0].id}/dismiss")
    assert "Python Intern" not in page.text
    assert client.post("/found/999/save").status_code == 404


def test_search_now_runs_in_the_background_and_not_twice(client, conn, boards):
    assert client.post("/found/search").status_code == 200
    with found._running:  # wait for it to finish
        assert titles(conn) == ["Python Intern"]
        page = client.post("/found/search")
        assert page.status_code == 409 and "already running" in page.text
        assert 'http-equiv="refresh"' in page.text
    page = client.post("/found/search")
    assert page.status_code == 409 and "less than a minute" in page.text


def test_settings_page_checks_new_boards(client, conn, boards):
    assert 'name="roles"' not in client.get("/profile").text
    text = client.get("/search-settings").text
    assert "Acme, https://jobs.lever.co/acme" in text
    form = {
        "roles": "Python", "locations": "Pune", "min_monthly_pay": "15,000",
        "boards": "Acme, https://jobs.lever.co/acme\nNew, https://jobs.lever.co/new",
    }  # fmt: skip
    boards["lever:new"] = SourceError("New's Lever board was not found.")
    page = client.post("/search-settings", data=form)
    assert page.status_code == 422 and "was not found" in page.text
    assert found.load_settings(conn) == SETTINGS
    boards["lever:new"] = []
    assert "Settings saved" in client.post("/search-settings", data=form).text
    saved = found.load_settings(conn)
    assert [board.token for board in saved.boards] == ["acme", "new"]
    assert (saved.min_monthly_pay, saved.remote, saved.exclude) == (15000, False, ())


@pytest.mark.parametrize(
    "field, value", [("roles", ""), ("min_monthly_pay", "lots"), ("boards", "Acme"),
                     ("boards", "LinkedIn, https://www.linkedin.com/jobs")],
)  # fmt: skip
def test_bad_settings_are_refused(client, conn, field, value):
    form = {"roles": "Python", "locations": "India", field: value}
    assert client.post("/search-settings", data=form).status_code == 422
    assert found.load_settings(conn) == found.DEFAULTS


def test_resume_is_shown_first_and_saved_only_when_i_say(client, conn):
    page = client.post("/resume/import")
    assert page.status_code == 422 and "Put resume.pdf in" in page.text
    web.RESUME_PATH.write_bytes(make_pdf("Asha", "SKILLS", "Python, SQL"))
    text = client.post("/resume/import").text
    assert "Python, SQL</textarea>" in text
    assert "<pre>Asha</pre>" in text  # what was left out
    assert found.load_resume(conn) is None
    page = client.post("/resume", data={"skills": "Python, Git", "projects": "One\nTwo"})
    assert "Resume saved" in page.text
    assert found.load_resume(conn) == Resume(skills=("Python", "Git"), projects=("One", "Two"))


def test_last_search_is_read_back(conn):
    assert found.last_search(conn) is None
    conn.execute(
        "INSERT INTO search_run (started_at, results) VALUES ('2027-01-05T10:00:00', '[]')"
    )
    assert found.last_search(conn).started_at == datetime(2027, 1, 5, 10)


def test_the_full_description_is_shown_when_there_is_one(client, conn):
    whole = replace(JOB, source_id="1", description="First line <b>\nLast line")
    part = replace(JOB, source_id="2", title="Other Intern", description="Only a bit", partial=True)
    found.store(conn, ACME.source, [whole, part])
    text = client.get("/").text
    assert text.count("<summary>Full description</summary>") == 1
    assert "First line &lt;b&gt;\nLast line" in text and "Only a bit" not in text
    assert "Only part of the description is available here" in text


def test_the_tables_say_where_a_job_was_found(client, conn):
    found.store(conn, "gmail:linkedin", alert_jobs(0))
    found.store(conn, ACME.source, [replace(JOB, title="Other Intern")])
    linkedin = '<a href="https://www.linkedin.com/jobs/view/0/" target="_blank" rel="noopener noreferrer">LinkedIn</a>'
    assert linkedin in client.get("/").text
    assert linkedin not in client.get("/status").text
    for item in found.list_new(conn):
        client.post(f"/found/{item.id}/save")
    text = client.get("/status").text
    assert linkedin in text and ">Lever</a>" in text and "Added by you" not in text


def test_the_application_page_opens_the_ad_in_one_click(client, conn):
    resume = {"name": "Asha Example", "contact": "asha@example.com", "skills": "Python", "projects": "Shop"}
    client.post("/resume", data=resume)
    found.store(conn, "gmail:linkedin", alert_jobs(0))
    text = client.post("/found/1/prepare").text
    assert 'href="https://www.linkedin.com/jobs/view/0/"' in text
    assert "Copy text, get PDF and open LinkedIn</a>" in text and "does not submit on websites" in text and "I applied</button>" in text


@pytest.mark.parametrize("where, at_home", [("status", 1), ("both", 0)])
def test_a_saved_job_is_removed_from_status_or_from_both(client, conn, where, at_home):
    found.store(conn, "gmail:linkedin", alert_jobs(0))
    client.post("/found/1/save")
    asked = client.get("/opportunities/1/delete").text
    assert 'value="status"' in asked and 'value="both"' in asked
    client.post("/opportunities/1/delete", data={"where": where})
    assert db.list_opportunities(conn) == []
    found.store(conn, "gmail:linkedin", alert_jobs(0))  # the next search changes nothing
    assert len(found.list_new(conn)) == at_home
    if at_home:
        client.post("/found/1/save")  # it can be saved again
        assert len(db.list_opportunities(conn)) == 1


def test_a_job_i_typed_in_has_only_one_way_to_be_removed(client, conn):
    db.add_opportunity(conn, "Acme", "Intern", "Text", db.Criteria(), None, None)
    asked = client.get("/opportunities/1/delete").text
    assert 'name="where"' not in asked and ">Remove</button>" in asked

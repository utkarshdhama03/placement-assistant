"""Sending, with a fake Gmail that only remembers. No test can send an email."""

import re
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timedelta
from email import message_from_bytes, policy

import pytest
from fastapi.testclient import TestClient

import app as web
import applications as apps
import autopilot
import database as db
import found
import gmail
from applications import SendSettings
from eligibility import Criteria, Flag, Profile
from sources import SourceError
from test_rules import TEXT
from test_tailor import RESUME

ME = "asha@example.com"
HR = "jobs@acme.example"
NOW = datetime.now().replace(hour=12, minute=0, second=0, microsecond=0)
LATER = NOW + timedelta(minutes=16)
SOON = NOW.date() + timedelta(days=10)
NOTICE = TEXT.replace(" by 20 January", "")


@pytest.fixture
def conn(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "DB_PATH", tmp_path / "test.db")
    monkeypatch.setattr(web, "RESUME_PATH", tmp_path / "resume.pdf")
    with closing(db.connect(tmp_path / "test.db")) as conn:
        db.save_profile(conn, Profile(8.1, ("CSE",), 2028, 0))
        found.save_resume(conn, RESUME)
        yield conn


@pytest.fixture
def outbox(monkeypatch):
    """What the fake Gmail was given. Set outbox.error to make it fail."""

    class Sent(list):
        error = None

    sent = Sent()

    def send(raw):
        if sent.error:
            raise sent.error
        sent.append(message_from_bytes(raw, policy=policy.default))

    monkeypatch.setattr(gmail, "own_address", lambda: ME)
    monkeypatch.setattr(gmail, "can_send", lambda: True)
    monkeypatch.setattr(gmail, "send_email", send)
    return sent


@pytest.fixture
def client(conn):
    return TestClient(web.app)


def add(conn, company="Acme", role="Python Intern", text=NOTICE, **criteria):
    return db.add_opportunity(
        conn, company, role, text, Criteria(**{"min_cgpa": 7} | criteria), SOON, "Rs 20,000 per month"
    )


def settings(conn, **values):
    apps.save_settings(conn, SendSettings(**values))


def go(conn, now=NOW):
    autopilot.run_round(conn, now, web.list_candidates, web.save_for_sending)


def statuses(conn):
    return [e.status for e in reversed(apps.list_entries(conn))]


def approve(client, number=1, **values):
    text = client.get(f"/opportunities/{number}/apply").text
    form = {name: re.search(rf'name="{name}" value="([^"]*)"', text)[1] for name in ("seen", "count", "mode")}
    return client.post(f"/opportunities/{number}/apply/send", data=form | values)


# Settings


def test_the_safe_settings_are_the_defaults(conn):
    assert apps.load_settings(conn) == SendSettings(auto=False, test=True, stopped=False)
    for broken in ("nonsense", "{}", '{"auto": "yes", "test": 0, "stopped": false}'):
        conn.execute("INSERT OR REPLACE INTO document VALUES ('sending', ?)", (broken,))
        assert apps.load_settings(conn) == SendSettings()


# Ask me first


def test_test_mode_sends_only_to_me_and_leaves_the_stage(client, conn, outbox):
    add(conn)
    page = approve(client)
    assert page.status_code == 200 and "A test was sent to your own address" in page.text
    [email] = outbox
    assert email["To"] == email["From"] == ME and HR in email["Subject"]
    assert email["Cc"] is None and email["Bcc"] is None
    assert db.get_opportunity(conn, 1).stage is db.Stage.SAVED


def test_a_real_send_moves_the_stage_and_keeps_the_exact_copy(client, conn, outbox):
    add(conn)
    settings(conn, test=False)
    pdf = (client.get("/opportunities/1/apply") and client.get("/opportunities/1/apply/resume.pdf")).content
    assert f"Sent to {HR}" in approve(client).text
    [email] = outbox
    assert email["To"] == HR and email["Subject"] == "Application for Python Intern - Asha Example"
    [attached] = email.iter_attachments()
    assert attached.get_content() == pdf and attached.get_filename() == "Asha_Example_Resume.pdf"
    assert db.get_opportunity(conn, 1).stage is db.Stage.APPLIED
    assert apps.get_copy(conn, 1).as_bytes() == email.as_bytes()
    assert client.get("/sending/1/resume.pdf").content == pdf
    db.delete_opportunity(conn, 1)
    assert statuses(conn) == ["sent"]  # the log stays


def test_what_i_did_not_see_is_not_sent(client, conn, outbox):
    add(conn)
    client.get("/opportunities/1/apply")
    old = client.post("/opportunities/1/apply/send", data={"seen": "old", "count": 0, "mode": "test"})
    assert old.status_code == 409 and not outbox
    text = client.get("/opportunities/1/apply").text
    seen = re.search(r'name="seen" value="(\w+)"', text)[1]
    form = {"seen": seen, "count": 0, "mode": "test"}
    assert client.post("/opportunities/1/apply/send", data=form).status_code == 200
    assert client.post("/opportunities/1/apply/send", data=form).status_code == 409  # a double click
    assert len(outbox) == 1


def form_of(conn, **changes):
    draft, _ = apps.load_draft(conn, 1)
    c = draft.content
    return {
        "summary": c.summary, "education": "\n".join(c.education), "skills": ", ".join(c.skills),
        "projects": web.projects_to_text(c.projects), "certifications": "\n".join(c.certifications),
        "show_cgpa": "yes", "recipient": draft.recipient, "subject": draft.subject, "body": draft.body,
    } | changes  # fmt: skip


def test_an_invented_resume_fact_cannot_be_ticked_away(client, conn, outbox):
    add(conn)
    client.get("/opportunities/1/apply")
    page = client.post("/opportunities/1/apply", data=form_of(conn, skills="Python, Kubernetes"))
    assert "Kubernetes is not in your master resume" in page.text
    draft, _ = apps.load_draft(conn, 1)
    form = {"seen": draft.key(), "count": 0, "checked": "yes", "mode": "test"}
    assert client.post("/opportunities/1/apply/send", data=form).status_code == 422
    assert not outbox


@pytest.mark.parametrize(
    "change, words",
    [
        ({"body": "I worked at Google."}, "Google"),
        ({"show_cgpa": ""}, "asks for your CGPA, but it is hidden"),
        ({"recipient": "other@acme.example"}, "does not clearly say to apply"),
    ],
)
def test_doubts_need_my_tick(client, conn, outbox, change, words):
    add(conn)
    client.get("/opportunities/1/apply")
    page = client.post("/opportunities/1/apply", data=form_of(conn, **change))
    assert words in page.text
    assert approve(client).status_code == 422 and not outbox
    assert approve(client, checked="yes").status_code == 200 and len(outbox) == 1


def test_a_late_or_second_application_needs_my_tick(client, conn, outbox):
    settings(conn, test=False)
    add(conn)
    approve(client)
    add(conn, company="ACME Pvt Ltd")  # the same job, saved twice
    page = approve(client, 2)
    assert page.status_code == 422 and "already applied" in page.text and len(outbox) == 1


def test_edits_and_answers_are_kept(client, conn):
    add(conn)
    client.get("/opportunities/1/apply")
    client.post("/opportunities/1/apply", data=form_of(conn, questions="What is your CGPA?\nWhy us?"))
    form = form_of(conn, questions="What is your CGPA?\nWhy us?")
    form |= {"old_question": ["What is your CGPA?", "Why us?"], "answer": ["8.1", "I like Python."]}
    text = client.post("/opportunities/1/apply", data=form).text
    assert apps.load_draft(conn, 1)[0].answers == ("8.1", "I like Python.")
    assert "I like Python." in text


def test_the_model_draft_keeps_my_answers_and_is_checked(client, conn, monkeypatch):
    add(conn)
    client.get("/opportunities/1/apply")
    client.post("/opportunities/1/apply", data=form_of(conn, questions="Your CGPA?\nWhy us?"))
    reply = ('{"body": "I led a team at Google.", "answers": [{"question": 1, "answer": "10"}, '
             '{"question": 2, "answer": "I use Python."}]}')  # fmt: skip
    monkeypatch.setattr(web, "ask_model", lambda *args: reply)
    text = client.post("/opportunities/1/apply/draft").text
    assert apps.load_draft(conn, 1)[0].answers == ("8.1", "I use Python.")
    assert "The name Google is not in your resume" in text and "asha@example.com" in text


def test_i_applied_keeps_a_copy_and_sends_nothing(client, conn, outbox):
    add(conn, text="A Python Intern role. Apply on our website.")
    text = client.get("/opportunities/1/apply").text
    assert "Send by email" not in text and "I applied" in text
    form = {n: re.search(rf'name="{n}" value="([^"]*)"', text)[1] for n in ("seen", "count")}
    client.post("/opportunities/1/apply/done", data=form)
    assert db.get_opportunity(conn, 1).stage is db.Stage.APPLIED
    assert statuses(conn) == ["by_me"] and not outbox
    assert client.get("/sending/1/resume.pdf").content.startswith(b"%PDF")


def test_a_found_job_can_be_prepared(client, conn):
    from test_found import JOB

    found.store(conn, JOB.source, [JOB])
    page = client.post("/found/1/prepare")
    assert page.url.path == "/opportunities/1/apply" and "Application: Python Intern" in page.text


# Trouble while sending


@pytest.mark.parametrize(
    "error, status", [(SourceError("Refused."), "failed"), (gmail.NoAnswer("Slow."), "unknown")]
)
def test_a_failed_send_is_never_tried_again(conn, client, outbox, error, status):
    add(conn)
    settings(conn, test=False)
    outbox.error = error
    approve(client)
    outbox.error = None
    apps.deliver(conn, 1)
    assert statuses(conn) == [status] and not outbox
    assert db.get_opportunity(conn, 1).stage is db.Stage.SAVED


def test_an_email_is_sent_at_most_once(conn, client, outbox):
    add(conn)
    approve(client)
    apps.deliver(conn, 1)
    apps.deliver(conn, 1)
    assert len(outbox) == 1


def ready(conn, test):
    """An approved email that is not sent yet."""
    add(conn)
    settings(conn, test=test)
    opportunity = db.get_opportunity(conn, 1)
    draft = apps.new_draft("Acme", "Python Intern", NOTICE, RESUME)
    return apps.queue(conn, opportunity, draft, b"%PDF", "Asha", NOW, auto=False, test=test)


def test_the_last_check_stops_a_real_email_in_test_mode(conn, outbox):
    number = ready(conn, test=False)
    settings(conn, test=True)
    assert apps.deliver(conn, number).status == "stopped" and not outbox


def test_a_test_stays_a_test_after_test_mode_is_turned_off(conn, outbox):
    number = ready(conn, test=True)
    settings(conn, test=False)
    assert apps.deliver(conn, number).status == "sent"
    assert [email["To"] for email in outbox] == [ME]


def test_a_wrong_or_extra_recipient_is_stopped(conn, outbox):
    number = ready(conn, test=True)
    raw = conn.execute("SELECT raw FROM outbox").fetchone()["raw"]
    with conn:
        conn.execute("UPDATE outbox SET raw = ?", (b"Bcc: x@evil.example\r\n" + raw,))
    assert apps.deliver(conn, number).status == "stopped" and not outbox


def test_the_stop_switch_stops_everything(conn, client, outbox):
    number = ready(conn, test=True)
    client.post("/sending/stop")
    assert apps.deliver(conn, number).status == "stopped"
    add(conn, company="Beta")
    draft_page = client.get("/opportunities/2/apply").text
    assert "All sending is stopped" in draft_page and "Approve and send" not in draft_page
    seen = apps.load_draft(conn, 2)[0].key()
    assert client.post("/opportunities/2/apply/send", data={"seen": seen, "count": 0, "mode": "test"}).status_code == 422
    assert not outbox
    client.post("/sending/allow")
    assert not apps.load_settings(conn).stopped


# Autonomous


def test_nothing_is_automatic_until_i_turn_it_on(conn, outbox):
    add(conn)
    go(conn)
    assert statuses(conn) == []


def test_an_automatic_email_waits_15_minutes_then_goes_once(conn, client, outbox):
    add(conn)
    settings(conn, auto=True)
    go(conn)
    go(conn, NOW + timedelta(minutes=14))
    assert statuses(conn) == ["held"] and not outbox
    assert "Cancel</button>" in client.get("/status").text
    go(conn, LATER)
    go(conn, LATER)
    assert statuses(conn) == ["sent"]
    assert outbox[0]["To"] == ME and f"[TEST for {HR}]" in outbox[0]["Subject"]
    assert "- Notes: Served it with FastAPI." not in outbox[0]["Subject"]
    for line in outbox[0].get_body().get_content().splitlines():
        if line.startswith("- ") and not line.startswith("- Skills"):
            assert line.split(": ", 1)[1] in RESUME.text()  # word for word


def test_an_automatic_real_email(conn, outbox):
    add(conn)
    settings(conn, auto=True, test=False)
    go(conn)
    go(conn, LATER)
    assert outbox[0]["To"] == HR and db.get_opportunity(conn, 1).stage is db.Stage.APPLIED


def test_a_cancelled_email_never_comes_back(conn, client, outbox):
    add(conn)
    settings(conn, auto=True)
    go(conn)
    assert client.post("/sending/1/cancel").status_code == 200
    go(conn, LATER)
    settings(conn, auto=True, test=False)
    go(conn, LATER)
    assert statuses(conn) == ["cancelled"] and not outbox
    assert client.post("/sending/1/cancel").status_code == 409


@pytest.mark.parametrize("new", [{"auto": False}, {"auto": True, "stopped": True}, {"auto": True, "test": False}])
def test_changing_a_setting_stops_waiting_emails(conn, outbox, new):
    add(conn)
    settings(conn, auto=True)
    go(conn)
    settings(conn, **new)
    assert statuses(conn) == ["stopped"]
    go(conn, LATER)
    assert not outbox


@pytest.mark.parametrize("what", ["resume", "stage", "deadline", "delete", "flag"])
def test_everything_is_checked_again_after_the_wait(conn, outbox, what):
    add(conn)
    settings(conn, auto=True)
    go(conn)
    if what == "resume":
        found.save_resume(conn, replace(RESUME, skills=("Python",)))
    elif what == "stage":
        db.change_stage(conn, 1, db.Stage.REJECTED)
    elif what == "delete":
        db.delete_opportunity(conn, 1)
    else:
        flags = (Flag("pay", "Check"),) if what == "flag" else ()
        day = NOW.date() - timedelta(days=1) if what == "deadline" else SOON
        db.add_version(conn, 1, NOTICE, Criteria(min_cgpa=7, flags=flags), day, "Rs 20,000 per month")
    go(conn, LATER)
    assert statuses(conn)[0] == ("cancelled" if what == "delete" else "stopped") and not outbox


def test_a_blocked_job_is_logged_once_with_the_reason(conn, client, outbox):
    add(conn, text=NOTICE + "\nA registration fee applies.")
    add(conn, company="Beta", text="No address here.")  # not an email job, so not logged
    settings(conn, auto=True)
    go(conn)
    go(conn)
    [entry] = apps.list_entries(conn)
    assert entry.status == "blocked" and "money" in entry.reason
    assert "asks for money" in client.get("/status").text


def test_the_daily_limit_counts_waiting_and_sent_emails(conn, outbox):
    for number in range(7):
        add(conn, company=f"Company{number}", text=NOTICE.replace("Acme", f"Company{number}"))
    settings(conn, auto=True)
    go(conn)
    assert sorted(statuses(conn)) == ["blocked"] * 2 + ["held"] * 5
    go(conn, LATER)
    assert len(outbox) == 5


def test_one_job_saved_twice_is_sent_once(conn, outbox):
    add(conn)
    add(conn)
    settings(conn, auto=True, test=False)
    go(conn)
    go(conn, LATER)
    assert len(outbox) == 1


def test_a_restart_starts_the_wait_again_and_repeats_nothing(conn, outbox):
    add(conn)
    settings(conn, auto=True)
    go(conn)
    with conn:
        apps.add_entry(conn, None, "B", "R", "sending", NOW, test=0, auto=0)
    apps.after_restart(conn, LATER)
    go(conn, LATER)
    assert not outbox and statuses(conn) == ["held", "unknown"]


def test_an_eligible_found_job_is_saved_when_it_is_queued(conn, outbox):
    from test_found import JOB

    text = "Python Intern in Pune. Minimum CGPA 7. Send your resume to jobs@acme.example."
    job = replace(JOB, company="Acme", description=text, location="Pune", internship=True, deadline=None)
    found.store(conn, JOB.source, [job])
    settings(conn, auto=True)
    go(conn)
    assert [(e.status, e.reason) for e in apps.list_entries(conn)] == [("held", "")]
    assert db.get_opportunity(conn, 1).company == "Acme" and found.list_new(conn) == []
    go(conn, LATER)
    assert statuses(conn) == ["sent"] and outbox[0]["To"] == ME


def test_an_old_page_cannot_turn_a_test_into_a_real_email(client, conn, outbox):
    add(conn)
    text = client.get("/opportunities/1/apply").text
    form = {n: re.search(rf'name="{n}" value="([^"]*)"', text)[1] for n in ("seen", "count", "mode")}
    settings(conn, test=False)
    assert client.post("/opportunities/1/apply/send", data=form).status_code == 409
    assert client.post("/opportunities/1/apply/send", data=form | {"mode": ""}).status_code == 409
    assert statuses(conn) == [] and not outbox


def test_two_blocked_openings_with_one_title_are_logged_once_each(conn, outbox):
    add(conn, text=NOTICE + "\nA registration fee applies.")
    add(conn, text=NOTICE + "\nBring your Aadhaar.")
    settings(conn, auto=True)
    for _ in range(3):
        go(conn)
    assert statuses(conn) == ["blocked", "blocked"]


def test_nothing_waits_without_permission_and_it_goes_on_once_given(conn, outbox, monkeypatch):
    add(conn)
    settings(conn, auto=True)
    monkeypatch.setattr(gmail, "can_send", lambda: False)
    go(conn)
    assert statuses(conn) == ["blocked"] and "Permission" in apps.list_entries(conn)[0].reason
    monkeypatch.setattr(gmail, "can_send", lambda: True)
    go(conn)
    assert statuses(conn) == ["blocked", "held"]


def test_a_lost_connection_does_not_change_an_email_that_was_sent(conn, client, outbox, monkeypatch):
    add(conn)
    approve(client)

    def offline():
        raise SourceError("No connection.")

    monkeypatch.setattr(gmail, "own_address", offline)
    assert apps.deliver(conn, 1).status == "sent"


def test_the_wait_starts_again_after_the_laptop_slept(conn, outbox):
    add(conn)
    settings(conn, auto=True)
    go(conn)
    apps.wait_again(conn, LATER)
    go(conn, LATER)
    assert statuses(conn) == ["held"] and not outbox


def test_no_name_in_the_resume_blocks(conn, outbox):
    add(conn)
    found.save_resume(conn, replace(RESUME, name="", contact=()))
    settings(conn, auto=True)
    go(conn)
    assert statuses(conn) == ["blocked"]


# The browser


def test_another_website_cannot_press_my_buttons(client, conn):
    evil = {"origin": "https://evil.example"}
    assert client.post("/sending", data={"mode": "auto"}, headers=evil).status_code == 403
    assert client.post("/sending", data={"mode": "auto"}, headers={"origin": "null"}).status_code == 403
    assert client.get("/sending", headers={"host": "evil.example"}).status_code == 403
    assert apps.load_settings(conn) == SendSettings()
    mine = {"origin": "http://testserver"}
    client.post("/sending", data={"mode": "auto", "test": "yes"}, headers=mine)
    assert apps.load_settings(conn) == SendSettings(auto=True)


def test_my_contact_details_are_suggested_from_the_pdf(client, conn, tmp_path):
    from test_pdf_text import make_pdf

    found.save_resume(conn, replace(RESUME, name="", contact=()))
    (tmp_path / "Asha_Resume.pdf").write_bytes(make_pdf("Asha Example +91 98765 43210"))
    text = client.get("/profile").text
    assert 'value="Asha Example"' in text and "+91 98765 43210" in text
    assert found.load_resume(conn).name == ""  # not saved until I press Save


def test_the_background_loop_runs_a_round_and_notices_sleep(conn, outbox, monkeypatch, capsys):
    times = iter([NOW] * 2 + [NOW + timedelta(seconds=20)] * 3 + [NOW + timedelta(hours=3)] * 3)

    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return next(times)

    class Stop:
        rounds = 0

        def wait(self, seconds):
            self.rounds += 1
            return self.rounds > 2

    add(conn)
    settings(conn, auto=True)
    monkeypatch.setattr(web, "datetime", Clock)
    monkeypatch.setattr(web, "autopilot", type("Fake", (), {"run_round": lambda *a: rounds.append(a[1])}))
    rounds, waits = [], []
    monkeypatch.setattr(apps, "wait_again", lambda conn, now: waits.append(now))
    web.send_while_running(Stop())
    assert "failed" not in capsys.readouterr().out
    assert len(rounds) == 2 and len(waits) == 2  # at the start, and after three hours asleep


def test_sending_settings_are_on_the_profile_page(client, conn):
    assert 'name="mode"' not in client.get("/status").text
    page = client.post("/sending", data={"mode": "auto", "test": "yes"})
    assert page.url.path == "/profile" and "Settings saved." in page.text
    assert 'value="auto" checked' in page.text
    assert "Autonomous mode is on." in client.get("/status").text
    client.post("/sending/stop")
    assert "All sending is stopped" in client.get("/profile").text


def test_a_job_put_back_on_home_is_not_made_automatically_again(conn, outbox):
    from test_found import JOB

    text = "Python Intern in Pune. Minimum CGPA 7. Send your resume to jobs@acme.example."
    job = replace(JOB, company="Acme", description=text, location="Pune", internship=True, deadline=None)
    found.store(conn, JOB.source, [job])
    settings(conn, auto=True)
    go(conn)
    db.delete_opportunity(conn, 1, keep_found=True)
    assert len(found.list_new(conn)) == 1
    go(conn)
    go(conn, LATER)
    settings(conn, auto=True, test=False)
    go(conn, LATER)
    assert statuses(conn) == ["cancelled"] and not outbox and len(found.list_new(conn)) == 1


@pytest.mark.parametrize("edited", [False, True])
def test_a_missing_name_is_asked_for_and_then_filled_in(client, conn, monkeypatch, edited):
    add(conn)
    found.save_resume(conn, replace(RESUME, name="", contact=()))
    monkeypatch.setattr(web, "add_contact", lambda resume: replace(resume, name=RESUME.name, contact=RESUME.contact))
    text = client.get("/opportunities/1/apply").text
    assert "Yes, use these</button>" in text and "I applied</button>" not in text
    if edited:
        draft = apps.load_draft(conn, 1)[0]
        body = draft.body.replace("Thank you for your time.", "Thank you.").strip()
        apps.save_draft(conn, 1, replace(draft, subject=draft.subject.strip(), body=body))
    client.get("/opportunities/1/apply")
    assert found.load_resume(conn).name == ""  # looking saves nothing
    form = {"name": RESUME.name, "contact": "\n".join(RESUME.contact)}
    text = client.post("/opportunities/1/apply/contact", data=form).text
    assert (found.load_resume(conn).name, found.load_resume(conn).contact) == (RESUME.name, RESUME.contact)
    draft = apps.load_draft(conn, 1)[0]
    assert draft.subject.endswith(f"- {RESUME.name}")
    assert draft.body.endswith("Regards,\n" + "\n".join([RESUME.name, *RESUME.contact]))
    assert ("Thank you.\n" in draft.body) is edited
    assert "First, add your name" not in text and "I applied</button>" in text

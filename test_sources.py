import io
import json
import urllib.error
from datetime import date

import pytest

import providers
import sources
from sources import Board, NotSetUp, RateLimited, SourceError, parse_board, read_board

REAL_FETCH = sources.fetch_json


@pytest.fixture
def reply(monkeypatch):
    """Answer every request with reply["data"], and record what was asked."""
    fake = {"asked": []}

    def fetch(url, name):
        fake["asked"].append(url)
        return fake["data"]

    monkeypatch.setattr(sources, "fetch_json", fetch)
    return fake


def test_greenhouse_job(reply):
    reply["data"] = {
        "jobs": [
            {
                "id": 7,
                "title": "AI Intern ",
                "location": {"name": "Bengaluru"},
                "content": "&lt;p&gt;Use Python &amp;amp; SQL&lt;/p&gt;&lt;ul&gt;&lt;li&gt;2028 batch&lt;/li&gt;&lt;/ul&gt;",
                "absolute_url": "https://job-boards.greenhouse.io/acme/jobs/7",
                "first_published": "2026-12-01T00:28:39-05:00",
                "application_deadline": None,
            }
        ]
    }
    [job] = read_board(Board("Acme", "greenhouse", "acme"))
    assert reply["asked"] == [
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
    ]
    assert (job.source, job.source_id, job.company) == ("greenhouse:acme", "7", "Acme")
    assert job.title == "AI Intern" and job.internship and not job.partial
    assert "Use Python & SQL" in job.description and "- 2028 batch" in job.description
    assert job.posted == date(2026, 12, 1)


def test_lever_job(reply):
    reply["data"] = [
        {
            "id": "a",
            "text": "Backend Developer",
            "categories": {"allLocations": ["Noida", "Pune"], "commitment": "Intern"},
            "country": "IN",
            "workplaceType": "remote",
            "descriptionPlain": "About us",
            "lists": [{"text": "You need", "content": "<li>Python</li>"}],
            "additionalPlain": "",
            "hostedUrl": "https://jobs.lever.co/acme/a",
            "salaryRange": {
                "currency": "INR", "min": 240000, "max": 360000, "interval": "per-year-salary",
            },
            "createdAt": 1796910160012,
        }
    ]  # fmt: skip
    [job] = read_board(Board("Acme", "lever", "acme"))
    assert job.location == "Noida; Pune, India"
    assert job.remote and job.internship
    assert "You need" in job.description and "- Python" in job.description
    assert job.monthly_pay == 30000
    assert job.pay == "INR 240,000 - 360,000 per year salary"


def test_ashby_job_and_unlisted_ones_are_left_out(reply):
    posting = {
        "id": "b",
        "title": "ML Engineer",
        "location": "HQ",
        "secondaryLocations": [{"location": "Pune"}],
        "address": {"postalAddress": {"addressCountry": "India"}},
        "employmentType": "Intern",
        "workplaceType": "Hybrid",
        "isRemote": True,
        "isListed": True,
        "descriptionPlain": "Text",
        "jobUrl": "https://jobs.ashbyhq.com/acme/b",
        "publishedAt": "2026-10-28T13:45:32.655+00:00",
        "compensation": {
            "compensationTierSummary": "₹30K",
            "summaryComponents": [
                {
                    "compensationType": "Salary", "currencyCode": "INR",
                    "interval": "1 MONTH", "maxValue": 30000,
                }
            ],
        },
    }  # fmt: skip
    reply["data"] = {"jobs": [posting, posting | {"id": "c", "isListed": False}]}
    [job] = read_board(Board("Acme", "ashby", "acme"))
    assert job.location == "HQ; Pune, India"
    assert job.internship and not job.remote
    assert (job.pay, job.monthly_pay) == ("₹30K", 30000)


ADZUNA = {
    "id": "9",
    "title": "<strong>Python</strong> Internship",
    "description": "Work with us…",
    "company": {"display_name": "Acme Pvt Ltd"},
    "location": {"display_name": "Bangalore, Karnataka"},
    "redirect_url": "https://www.adzuna.in/land/ad/9",
    "created": "2026-12-20T10:00:00Z",
    "salary_min": 240000,
    "salary_max": 360000,
    "salary_is_predicted": "0",
}


def add_keys():
    providers.ENV_FILE.write_text("ADZUNA_APP_ID=my-id\nADZUNA_APP_KEY=my-secret")


def test_adzuna_job_is_marked_as_partial(reply):
    add_keys()
    reply["data"] = {"results": [ADZUNA, ADZUNA | {"id": "10", "salary_is_predicted": "1"}]}
    job, estimate = sources.read_adzuna({"what_or": "Python"})
    assert "/jobs/in/search/1?" in reply["asked"][0]
    assert "what_or=Python" in reply["asked"][0]
    assert job.partial and job.internship
    assert job.title == "Python Internship"
    assert job.location == "Bangalore, Karnataka, India"
    assert (job.pay, job.monthly_pay) == ("Rs 240,000 - 360,000 a year", 30000)
    assert "estimate" in estimate.pay and estimate.monthly_pay is None


def test_adzuna_without_keys_says_what_is_missing():
    with pytest.raises(NotSetUp, match="ADZUNA_APP_ID"):
        sources.read_adzuna({})


def test_adzuna_is_off_unless_i_turn_it_on():
    assert not sources.adzuna_enabled()
    add_keys()
    assert not sources.adzuna_enabled()  # keys alone are not enough
    providers.ENV_FILE.write_text("ADZUNA_ENABLED=yes")
    assert sources.adzuna_enabled()


def test_roles_are_combined_to_save_requests():
    assert sources.adzuna_searches(("AI", "Python", "Machine learning"), True) == [
        {"what_or": "AI Python", "what_and": "internship"},
        {"what_phrase": "Machine learning", "what_and": "internship"},
    ]


@pytest.mark.parametrize("data", [{}, {"jobs": [{"id": 1}]}, {"jobs": None}, []])
def test_a_changed_format_is_a_clear_error(reply, data):
    reply["data"] = data
    with pytest.raises(SourceError, match="form that changed"):
        read_board(Board("Acme", "greenhouse", "acme"))


def test_only_web_links_are_accepted():
    with pytest.raises(SourceError):
        sources._link("javascript:alert(1)")


@pytest.mark.parametrize(
    "error, expected",
    [
        (429, RateLimited),
        (404, SourceError),
        (500, SourceError),
        (TimeoutError(), SourceError),
        (urllib.error.URLError("https://x?app_key=my-secret"), SourceError),
    ],
)
def test_errors_never_show_the_key(monkeypatch, capsys, error, expected):
    url = "https://api.example/x?app_key=my-secret"
    if isinstance(error, int):
        error = urllib.error.HTTPError(url, error, "my-secret", {}, io.BytesIO(b""))

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(sources.urllib.request, "urlopen", fail)
    with pytest.raises(expected) as caught:
        REAL_FETCH(url, "Adzuna")
    assert "my-secret" not in str(caught.value)
    assert caught.value.__suppress_context__
    assert "my-secret" not in "".join(capsys.readouterr())
    add_keys()
    assert "my-secret" not in repr(sources.adzuna_keys())


@pytest.mark.parametrize(
    "address, kind, token",
    [
        ("https://jobs.lever.co/paytm/some-job", "lever", "paytm"),
        ("https://boards.greenhouse.io/groww", "greenhouse", "groww"),
        ("https://jobs.ashbyhq.com/sarvam/", "ashby", "sarvam"),
    ],
)
def test_board_addresses(address, kind, token):
    board = parse_board("Acme", address)
    assert (board.kind, board.token) == (kind, token)
    assert parse_board("Acme", board.address) == board


@pytest.mark.parametrize(
    "address", ["https://www.linkedin.com/jobs", "jobs.lever.co/paytm", "https://jobs.lever.co/"]
)
def test_other_sites_are_refused(address):
    with pytest.raises(ValueError, match="Greenhouse, Lever or Ashby"):
        parse_board("Acme", address)

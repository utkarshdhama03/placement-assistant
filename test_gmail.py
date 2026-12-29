import base64
import hashlib
import json
from contextlib import closing
from datetime import date
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient

import app as web
import database as db
import gmail
from sources import SourceError

CLIENT = {"installed": {"client_id": "my-id", "client_secret": "my-secret"}}


@pytest.fixture
def client_file():
    path = gmail.HERE / "client_secret_1.apps.googleusercontent.com.json"
    path.write_text(json.dumps(CLIENT))
    return path


@pytest.fixture
def google(monkeypatch, client_file):
    """A fake Google. It answers from a table and remembers what was asked."""
    fake = {"asked": [], "token": {"access_token": "access", "refresh_token": "refresh",
                                   "scope": gmail.SCOPE}, "mail": {}}  # fmt: skip

    def call(url, form=None, token=""):
        fake["asked"].append((url, form))
        if url == gmail.TOKEN_URL:
            if isinstance(fake["token"], Exception):
                raise fake["token"]
            return fake["token"]
        if url == gmail.REVOKE_URL:
            return {}
        assert token == "access"
        path, query = urlsplit(url).path, parse_qs(urlsplit(url).query)
        name = path.rpartition("/")[2]
        if name == "messages":
            return {"messages": [{"id": key} for key in fake["mail"]]} if fake["mail"] else {}
        message = fake["mail"][name]
        if query["format"] == ["metadata"]:
            assert query["metadataHeaders"] == ["From"]
            return {"payload": {"headers": message["payload"]["headers"]}}
        return message

    monkeypatch.setattr(gmail, "call_google", call)
    return fake


def message(sender, text="", html=""):
    def part(kind, content, **extra):
        data = base64.urlsafe_b64encode(content.encode()).decode().rstrip("=")
        return {"mimeType": kind, "body": {"data": data}, **extra}

    return {
        "internalDate": "1798500000000",
        "payload": {
            "mimeType": "multipart/mixed",
            "headers": [{"name": "From", "value": sender}],
            "parts": [
                {"mimeType": "multipart/alternative",
                 "parts": [part("text/plain", text), part("text/html", html)]},
                part("text/plain", "attached", filename="notes.txt"),
            ],
        },
    }  # fmt: skip


def connect():
    state = parse_qs(urlsplit(gmail.start_sign_in("http://127.0.0.1:8000/gmail/callback")).query)
    gmail.finish_sign_in(state["state"][0], "code")


def test_sign_in_asks_for_read_only_and_stores_only_the_lasting_token(google):
    address = gmail.start_sign_in("http://127.0.0.1:8000/gmail/callback")
    asked = {key: value[0] for key, value in parse_qs(urlsplit(address).query).items()}
    assert asked["scope"] == "https://www.googleapis.com/auth/gmail.readonly"
    assert "my-secret" not in address
    gmail.finish_sign_in(asked["state"], "the-code")
    form = google["asked"][0][1]
    digest = hashlib.sha256(form["code_verifier"].encode()).digest()
    assert base64.urlsafe_b64encode(digest).decode().rstrip("=") == asked["code_challenge"]
    saved = json.loads((gmail.HERE / gmail.TOKEN_NAME).read_text())
    assert saved == {"refresh_token": "refresh"}
    with pytest.raises(SourceError):  # a state works once
        gmail.finish_sign_in(asked["state"], "the-code")


def test_a_sign_in_not_started_here_is_refused(google):
    with pytest.raises(SourceError, match="not started here"):
        gmail.finish_sign_in("made-up", "code")
    assert not google["asked"] and not gmail.is_connected()


@pytest.mark.parametrize(
    "change, words", [({"scope": "openid"}, "not ticked"), ({"refresh_token": ""}, "lasting")]
)
def test_an_incomplete_permission_is_refused(google, change, words):
    google["token"] |= change
    with pytest.raises(SourceError, match=words):
        connect()
    assert not gmail.is_connected()


def test_only_the_given_senders_are_read(google):
    connect()
    google["mail"] = {
        "1": message("Alerts <alerts@internshala.com>", "one", "<p>one</p>"),
        "2": message("Bank <me@bank.example>", "private"),
        "3": message('"alerts@internshala.com" <x@evil.example>', "trick"),
        "4": message("x@notinternshala.com", "trick"),
        "5": message("x@mail.internshala.com", "five"),
    }
    emails = gmail.read_emails(("internshala.com",), 14)
    assert [(e.text, e.html) for e in emails] == [("one", "<p>one</p>"), ("five", "")]
    assert emails[0].received == date.fromtimestamp(1798500000)
    urls = [url for url, _ in google["asked"]]
    assert "from%3A%28internshala.com%29+newer_than%3A14d" in urls[2]
    assert [u.split("/")[-1] for u in urls if "format=full" in u] == ["1?format=full", "5?format=full"]


def test_a_full_address_does_not_cover_its_domain():
    senders = ("jobalerts-noreply@linkedin.com",)
    assert gmail._is_from("LinkedIn <jobalerts-noreply@linkedin.com>", senders)
    assert not gmail._is_from("LinkedIn <messages-noreply@linkedin.com>", senders)


def test_secrets_are_not_shown(client_file):
    assert "my-secret" not in repr(gmail.load_client())
    client_file.write_text(json.dumps({"web": {"client_id": "x"}}))
    with pytest.raises(SourceError, match="Desktop app"):
        gmail.load_client()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(web, "DB_PATH", tmp_path / "test.db")
    with closing(db.connect(tmp_path / "test.db")):
        return TestClient(web.app, follow_redirects=False)


def test_the_page_connects_and_disconnects(client, google, client_file):
    assert "Connect Gmail</button>" in client.get("/profile").text
    start = client.post("/gmail/connect")
    assert start.status_code == 303 and start.headers["location"].startswith(gmail.AUTH_URL)
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    done = client.get("/gmail/callback", params={"state": state, "code": "abc"})
    assert done.headers["location"] == "/profile#alerts"
    text = client.get("/profile").text
    assert "Gmail is connected" in text and "my-secret" not in text and "refresh" not in text
    client.post("/gmail/disconnect")
    assert not gmail.is_connected()
    assert google["asked"][-1] == (gmail.REVOKE_URL, {"token": "refresh"})


def test_cancelling_or_missing_the_file_gives_a_clear_message(client, google, client_file):
    start = client.post("/gmail/connect")
    state = parse_qs(urlsplit(start.headers["location"]).query)["state"][0]
    page = client.get("/gmail/callback", params={"state": state, "error": "access_denied"})
    assert page.status_code == 422 and "cancelled" in page.text
    client_file.unlink()
    assert "Not connected" in client.get("/profile").text
    assert client.post("/gmail/connect").status_code == 422


def test_sending_is_a_separate_permission_with_its_own_token(client, google):
    connect()
    assert gmail.is_connected() and not gmail.can_send()
    google["token"] = google["token"] | {"scope": gmail.SEND_SCOPE, "refresh_token": "send"}
    start = client.post("/sending/connect").headers["location"]
    asked = parse_qs(urlsplit(start).query)
    assert asked["scope"] == ["https://www.googleapis.com/auth/gmail.send"]
    done = client.get("/gmail/callback", params={"state": asked["state"][0], "code": "x"})
    assert done.headers["location"] == "/profile#sending"
    tokens = [json.loads((gmail.HERE / n).read_text()) for n in (gmail.TOKEN_NAME, gmail.SEND_TOKEN_NAME)]
    assert tokens == [{"refresh_token": "refresh"}, {"refresh_token": "send"}]
    client.post("/sending/disconnect")
    assert gmail.is_connected() and not gmail.can_send()
    assert not any(url == gmail.REVOKE_URL for url, _ in google["asked"])


def test_disconnecting_reading_ends_sending_too(google):
    connect()
    (gmail.HERE / gmail.SEND_TOKEN_NAME).write_text('{"refresh_token": "send"}')
    gmail.disconnect()
    assert not gmail.can_send()


def test_sending_needs_the_permission(google):
    connect()
    with pytest.raises(SourceError, match="not given"):
        gmail.send_email(b"To: x@example.com\r\n\r\nhi")
    assert not any("send" in url for url, _ in google["asked"])


def test_the_email_is_handed_to_gmail_as_written(monkeypatch, google):
    (gmail.HERE / gmail.SEND_TOKEN_NAME).write_text('{"refresh_token": "send"}')
    seen, usual = {}, gmail.call_google

    def call(url, form=None, token="", body=None):
        if url.endswith("/send"):
            seen.update(body=body, token=token)
            return {"id": "1"}
        return usual(url, form, token)

    monkeypatch.setattr(gmail, "call_google", call)
    gmail.send_email(b"To: me@example.com\r\n\r\nhi")
    assert base64.urlsafe_b64decode(seen["body"]["raw"]) == b"To: me@example.com\r\n\r\nhi"
    assert seen["token"] == "access"

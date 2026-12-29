"""Read job alert emails with the official Gmail API. Read-only.

Google's permission covers the whole mailbox, because it has no smaller one for
reading text. So this file limits itself: it searches only for the senders it is
given, and checks the sender again before it asks for any email's text.

Docs read on 2026-12-29:
    https://developers.google.com/identity/protocols/oauth2/native-app
    https://support.google.com/cloud/answer/15544987 (Personal mode)
    https://developers.google.com/workspace/gmail/api/reference/rest
"""

import base64
import hashlib
import json
import os
import secrets
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from email.utils import parseaddr
from pathlib import Path
from urllib.parse import urlencode

from sources import RateLimited, SourceError

HERE = Path(__file__).parent  # holds client_secret*.json, downloaded from Google
TOKEN_NAME = "google_token.json"
SCOPE = "https://www.googleapis.com/auth/gmail.readonly"
# Sending is a separate permission with its own sign-in and its own file. Google does
# not let a desktop app add a permission to an earlier sign-in.
SEND_TOKEN_NAME = "google_token_send.json"
SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
REVOKE_URL = "https://oauth2.googleapis.com/revoke"
MESSAGES_URL = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
PROFILE_URL = "https://gmail.googleapis.com/gmail/v1/users/me/profile"
MOST_EMAILS = 40  # for each site and search, which stays well inside Google's limits
SIGN_IN_AGAIN = "The Gmail sign-in no longer works. Connect it again."


class NoAnswer(SourceError):
    """Google did not answer clearly, so the request may or may not have worked."""


@dataclass(frozen=True)
class Client:
    id: str
    secret: str = field(repr=False)


@dataclass(frozen=True)
class Email:
    received: date
    text: str = field(repr=False)
    html: str = field(repr=False)


# Files with secrets. Git ignores both.


def load_client() -> Client | None:
    """Read the file downloaded from Google, or return None if it is not there."""
    files = sorted(HERE.glob("client_secret*.json"), key=lambda p: p.stat().st_mtime)
    if not files:
        return None
    try:
        data = json.loads(files[-1].read_text(encoding="utf-8"))["installed"]
        return Client(data["client_id"], data.get("client_secret", ""))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        raise SourceError(
            "The client_secret file is not for a Desktop app. Create a client of type "
            "Desktop app and download its file."
        ) from None


def is_connected() -> bool:
    return (HERE / TOKEN_NAME).exists()


def can_send() -> bool:
    return (HERE / SEND_TOKEN_NAME).exists()


def _save_token(refresh_token: str, name: str) -> None:
    path = HERE / name
    new = path.with_suffix(".new.json")
    new.write_text(json.dumps({"refresh_token": refresh_token}), encoding="utf-8")
    os.replace(new, path)  # never leaves half a file


def _load_token(name: str = TOKEN_NAME) -> str:
    try:
        data = json.loads((HERE / name).read_text(encoding="utf-8"))
        return data["refresh_token"]
    except (OSError, ValueError, KeyError, TypeError):
        raise SourceError(SIGN_IN_AGAIN) from None


# Talking to Google


def call_google(
    url: str, form: dict | None = None, token: str = "", body: dict | None = None
) -> dict:
    """GET, or POST a form or a JSON body. Errors never repeat what was sent or received."""
    data, headers = None, {"User-Agent": "python-client/1.0"}
    if form is not None:
        data = urlencode(form).encode()
    if body is not None:
        data, headers["Content-Type"] = json.dumps(body).encode(), "application/json"
    request = urllib.request.Request(url, data, headers)
    if token:
        request.add_unredirected_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            return json.loads(response.read() or b"{}")
    except urllib.error.HTTPError as error:
        code = error.code
        try:
            reason = json.loads(error.read()).get("error")
        except (OSError, ValueError, AttributeError):
            reason = None
        error.close()
        if reason in ("invalid_client", "deleted_client", "unauthorized_client"):
            raise SourceError(
                "Google does not accept the client_secret file. Create a new Desktop app "
                "client and download its file."
            ) from None
        if reason == "invalid_grant" or code == 401:
            raise SourceError(SIGN_IN_AGAIN) from None
        if code == 429:
            raise RateLimited("Gmail asked us to slow down. Try later.") from None
        if code == 403:
            raise SourceError(
                "Gmail refused the request. Check that the Gmail API is enabled in "
                "your Google project, then wait a few minutes."
            ) from None
        kind = NoAnswer if code >= 500 else SourceError
        raise kind(f"Google reported an error ({code}).") from None
    except TimeoutError:
        raise NoAnswer("Google took too long to answer.") from None
    except OSError:
        raise NoAnswer("Google could not be reached.") from None
    except ValueError:
        raise NoAnswer("Google sent an answer that could not be read.") from None


# Signing in. Google sends the browser back to this app with a one-time code.

# state: (verifier, address, time, scope)
_pending: dict[str, tuple[str, str, float, str]] = {}
SIGN_IN_SECONDS = 600


def start_sign_in(redirect_uri: str, scope: str = SCOPE) -> str:
    """Return the Google address to open."""
    client = load_client()
    if client is None:
        raise SourceError("Put the client_secret file in the project folder first.")
    state, verifier = secrets.token_urlsafe(32), secrets.token_urlsafe(64)
    _pending.clear()  # only the newest attempt counts
    _pending[state] = (verifier, redirect_uri, time.monotonic(), scope)
    digest = hashlib.sha256(verifier.encode()).digest()
    return f"{AUTH_URL}?" + urlencode(
        {
            "client_id": client.id,
            "redirect_uri": redirect_uri,
            "response_type": "code",
            "scope": scope,
            "state": state,
            "code_challenge": base64.urlsafe_b64encode(digest).rstrip(b"=").decode(),
            "code_challenge_method": "S256",
            "access_type": "offline",
            "prompt": "consent",
        }
    )


def finish_sign_in(state: str, code: str) -> str:
    """Swap the one-time code for a lasting token, and store it. Return the permission."""
    verifier, redirect_uri, started, scope = _pending.pop(state, ("", "", 0.0, ""))
    if not verifier or time.monotonic() - started > SIGN_IN_SECONDS:
        raise SourceError("This sign-in was not started here, or took too long. Try again.")
    if not code:
        raise SourceError("Google sign-in was cancelled. Nothing was connected.")
    client = load_client()
    if client is None:
        raise SourceError("Put the client_secret file in the project folder first.")
    reply = call_google(
        TOKEN_URL,
        {
            "client_id": client.id,
            "client_secret": client.secret,
            "code": code,
            "code_verifier": verifier,
            "grant_type": "authorization_code",
            "redirect_uri": redirect_uri,
        },
    )
    if scope not in str(reply.get("scope")).split():
        raise SourceError("The Gmail permission was not ticked. Try again and tick it.")
    if not reply.get("refresh_token"):
        raise SourceError("Google did not allow a lasting sign-in. Try again.")
    _save_token(reply["refresh_token"], TOKEN_NAME if scope == SCOPE else SEND_TOKEN_NAME)
    return scope


def disconnect() -> None:
    """Forget both tokens here, and ask Google to cancel them.

    Google cancels every permission of this app at once, so sending ends as well.
    """
    try:
        call_google(REVOKE_URL, {"token": _load_token()})
    finally:
        (HERE / TOKEN_NAME).unlink(missing_ok=True)
        stop_sending()


def stop_sending() -> None:
    """Forget only the sending token. Cancelling it at Google would end reading too."""
    (HERE / SEND_TOKEN_NAME).unlink(missing_ok=True)


def _access_token(name: str = TOKEN_NAME) -> str:
    client = load_client()
    if client is None:
        raise SourceError("The client_secret file is missing from the project folder.")
    reply = call_google(
        TOKEN_URL,
        {
            "client_id": client.id,
            "client_secret": client.secret,
            "refresh_token": _load_token(name),
            "grant_type": "refresh_token",
        },
    )
    try:
        return reply["access_token"]
    except KeyError:
        raise SourceError(SIGN_IN_AGAIN) from None


# Sending


def own_address() -> str:
    """Ask Google which address is mine. I never type it, so a test cannot go astray."""
    if not is_connected():
        raise SourceError("Connect Gmail for reading first, so the app knows your own address.")
    address = call_google(PROFILE_URL, token=_access_token()).get("emailAddress")
    if not isinstance(address, str) or "@" not in address:
        raise SourceError("Google did not say what your address is.")
    return address


def send_email(raw: bytes) -> None:
    """Send one finished email. Only applications.deliver() may call this."""
    if not can_send():
        raise SourceError("Permission to send is not given yet. See Sending.")
    try:
        token = _access_token(SEND_TOKEN_NAME)
    except NoAnswer as error:
        raise SourceError(str(error)) from None  # nothing was handed over yet
    body = {"raw": base64.urlsafe_b64encode(raw).decode()}
    call_google(f"{MESSAGES_URL}/send", token=token, body=body)


# Reading


def _is_from(header: str, senders: tuple[str, ...]) -> bool:
    """A sender is a full address, or a domain that also covers its subdomains."""
    address = parseaddr(header)[1].casefold()
    domain = address.rpartition("@")[2]
    return any(
        address == sender if "@" in sender else ("." + domain).endswith("." + sender)
        for sender in senders
    )


def read_emails(senders: tuple[str, ...], days: int) -> list[Email]:
    """Return the newest emails from these senders. No other email's text is asked for."""
    token = _access_token()
    query = {
        "q": f"from:({' OR '.join(senders)}) newer_than:{days}d",
        "maxResults": MOST_EMAILS,
    }
    emails = []
    listed = call_google(f"{MESSAGES_URL}?{urlencode(query)}", token=token)
    for item in listed.get("messages", []):
        address = f"{MESSAGES_URL}/{item['id']}"
        # Gmail's search is loose, so look at the sender alone before the text.
        only = urlencode({"format": "metadata", "metadataHeaders": "From"})
        head = call_google(f"{address}?{only}", token=token)
        headers = head.get("payload", {}).get("headers", [])
        sender = [h["value"] for h in headers if h["name"].casefold() == "from"]
        if len(sender) != 1 or not _is_from(sender[0], senders):
            continue
        full = call_google(f"{address}?format=full", token=token)
        parts = {"text/plain": "", "text/html": ""}
        _collect(full.get("payload", {}), parts)
        received = datetime.fromtimestamp(int(full["internalDate"]) / 1000).date()
        emails.append(Email(received, parts["text/plain"], parts["text/html"]))
    return emails


def _collect(part: dict, parts: dict[str, str]) -> None:
    """Gather the text of an email. Attachments are never read."""
    data = part.get("body", {}).get("data")
    if part.get("mimeType") in parts and data and not part.get("filename"):
        padded = data + "=" * (-len(data) % 4)
        text = base64.urlsafe_b64decode(padded).decode("utf-8", "replace")
        parts[part["mimeType"]] += text
    for child in part.get("parts", []):
        _collect(child, parts)

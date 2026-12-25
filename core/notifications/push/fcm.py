"""The client of Google's push service, Firebase Cloud Messaging (HTTP v1), for #746.

Google hands messages for iPhones on to Apple. ``Sender.send`` never raises for a refused
message: it returns an ``Outcome``. Reasons hold an error code only; Google's own error texts
can repeat the token, so they are never stored or logged.
"""

from __future__ import annotations

import datetime as dt
import json
import logging
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import urllib3
from django.conf import settings
from google.auth.exceptions import GoogleAuthError, RefreshError, TransportError
from google.auth.transport.urllib3 import Request
from google.oauth2 import service_account

logger = logging.getLogger(__name__)

SCOPE = "https://www.googleapis.com/auth/firebase.messaging"
URL = "https://fcm.googleapis.com/v1/projects/{project}/messages:send"
TIMEOUT = urllib3.Timeout(connect=5, read=10)
MINUTE = dt.timedelta(minutes=1)
MAX_RETRY_AFTER = dt.timedelta(hours=1)

SENT = "sent"
DEAD = "dead"  # the token is no longer good: forget it
RETRY = "retry"
FAILED = "failed"

DEAD_CODES = {"UNREGISTERED", "SENDER_ID_MISMATCH"}


@dataclass(frozen=True)
class Outcome:
    kind: str
    code: str = ""
    retry_after: dt.timedelta | None = None


class NotConfigured(Exception):
    """No usable service account; the text says why and is safe to show."""


@lru_cache(maxsize=1)
def http_pool() -> urllib3.PoolManager:
    return urllib3.PoolManager(timeout=TIMEOUT, retries=False)


@lru_cache(maxsize=2)
def _credentials(value: str):
    """The service account in ``value``: its JSON, or the path of its file. Kept for the life of
    the process, so the access token it holds is reused until it runs out."""
    try:
        text = value if value.lstrip().startswith("{") else Path(value).read_text()
        info = json.loads(text)
        found = service_account.Credentials.from_service_account_info(info, scopes=[SCOPE])
        if not found.project_id:
            raise ValueError
    except OSError, ValueError, TypeError, AttributeError, GoogleAuthError:
        # The cause can quote the key, so it is not chained.
        raise NotConfigured("The push service account setting cannot be read.") from None
    return found


def configured_sender() -> Sender:
    value = settings.FCM_SERVICE_ACCOUNT.strip()
    if not value:
        raise NotConfigured("No push service account is configured.")
    credentials = _credentials(value)
    return Sender(http_pool(), credentials, credentials.project_id)


class Sender:
    def __init__(self, http, credentials, project: str):
        self.http = http
        self.credentials = credentials
        self.url = URL.format(project=project)
        #: Set when no access token could be had: the rest of the pass does not ask again.
        self._no_access: Outcome | None = None

    def _authorize(self) -> Outcome | None:
        if self._no_access is None and not self.credentials.valid:
            try:
                self.credentials.refresh(Request(self.http))
            except TransportError:
                self._no_access = Outcome(RETRY, "NO_ACCESS_TOKEN")
            except RefreshError as exc:
                kind = RETRY if exc.retryable else FAILED
                self._no_access = Outcome(kind, "SERVICE_ACCOUNT_REFUSED")
            if self._no_access is not None:
                logger.warning("Push: no access token (%s)", self._no_access.code)
        return self._no_access

    def send(self, token: str, message: dict) -> Outcome:
        if (stop := self._authorize()) is not None:
            return stop
        body = json.dumps({"message": {"token": token, **message}}, ensure_ascii=False).encode()
        try:
            response = self.http.request(
                "POST",
                self.url,
                body=body,
                headers={
                    "Authorization": f"Bearer {self.credentials.token}",
                    "Content-Type": "application/json; charset=utf-8",
                },
                timeout=TIMEOUT,
                retries=False,
                redirect=False,
            )
        except urllib3.exceptions.HTTPError:
            return Outcome(RETRY, "NO_CONNECTION")
        outcome = _read(response.status, response.data, response.headers)
        if response.status == 401 and outcome.kind == RETRY:
            self.credentials.token = None  # ask for a new one before the next message
        return outcome


def _read(status: int, data: bytes, headers) -> Outcome:
    if status == 200:
        return Outcome(SENT)
    error, code, about_token = _parse_error(data)
    code = code or str(error.get("status") or f"HTTP_{status}")[:40]
    if code in DEAD_CODES or (code == "INVALID_ARGUMENT" and about_token):
        return Outcome(DEAD, code)
    if code == "THIRD_PARTY_AUTH_ERROR":  # the Apple key in the Firebase project
        return Outcome(FAILED, code)
    if status in (401, 429) or status >= 500:
        wait = _retry_after(headers)
        return Outcome(RETRY, code, max(wait or MINUTE, MINUTE) if status == 429 else wait)
    return Outcome(FAILED, code)


def _parse_error(data: bytes) -> tuple[dict, str, bool]:
    """``(error, FCM error code, whether the token is what is wrong)``."""
    try:
        error = json.loads(data)["error"]
        details = error.get("details") or []
        code = next(
            (str(d["errorCode"]) for d in details if d.get("@type", "").endswith("FcmError")), ""
        )
        fields = [
            violation.get("field")
            for d in details
            if d.get("@type", "").endswith("BadRequest")
            for violation in d.get("fieldViolations") or []
        ]
        about_token = "message.token" in fields or (
            not fields and "registration token" in str(error.get("message", ""))
        )
    except ValueError, KeyError, TypeError, AttributeError:
        return {}, "", False
    return error, code, about_token


def _retry_after(headers) -> dt.timedelta | None:
    value = headers.get("Retry-After") or ""
    if not value.isdecimal():
        return None
    return dt.timedelta(seconds=min(int(value), int(MAX_RETRY_AFTER.total_seconds())))

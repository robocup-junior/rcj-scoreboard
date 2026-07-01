"""Authenticated CatiGoal webapp session for pushing results back (issue #100).

CatiGoal exposes no token write API. The only way to write is to impersonate a
browser session against its Django ``/webapp/`` surface, exactly as the
reference implementation (``dbscoach/catigoal-api-adapters``) demonstrates:

    GET  /webapp/login/            -> obtain the CSRF token (cookie + form field)
    POST /webapp/login/            -> username/password -> sets the sessionid cookie
    POST /webapp/match/update/     -> CSRF-protected write (X-CSRFToken + cookie)

Kept dependency-free (stdlib ``urllib`` + manual cookie handling, like the
read-only ``client.py``). The HTTP transport is injectable (``opener``) so the
whole flow is unit-testable without touching the network.

WARNING — unverified write contract: the exact field names ``/webapp/match/
update/`` expects are NOT published and are not exercisable without live
credentials. ``build_match_update_payload`` encodes a best-effort mapping
(mirroring the public read feed's ``goals1``/``goals2``/``points1``/``points2``
plus the ``match_number`` key from ``/webapp/match/list/``) and is the single
place to correct once the real request is captured from the browser. The push
command defaults to dry-run so nothing is written until this is confirmed.
"""

import re
import urllib.parse
import urllib.request

from .client import CatigoalError

DEFAULT_BASE_URL = "https://catigoal.com"
_USER_AGENT = "Mozilla/5.0 (rcj-scoreboard CatiGoal push adapter)"
_CSRF_INPUT_RE = re.compile(r'name="csrfmiddlewaretoken"\s+value="([^"]+)"')


class CatigoalAuthError(CatigoalError):
    """Login failed (bad credentials, no sessionid cookie, CSRF missing)."""


class CatigoalSession:
    """A logged-in CatiGoal browser session.

    ``opener`` defaults to a plain urllib opener; tests inject a fake whose
    ``.open(request, timeout=...)`` returns a response exposing ``.read()`` and
    ``.headers`` (with ``get_all('Set-Cookie')``). Cookies are tracked manually
    (name -> value) rather than via a CookieJar so the same code path is exact
    under test and in production.
    """

    def __init__(self, base_url=DEFAULT_BASE_URL, *, opener=None, timeout=30):
        self.base_url = base_url.rstrip("/")
        self._opener = opener or urllib.request.build_opener()
        self._timeout = timeout
        self._cookies: dict[str, str] = {}

    # --- low-level HTTP ---------------------------------------------------

    def _absolute(self, path):
        return path if path.startswith("http") else f"{self.base_url}{path}"

    def _store_cookies(self, response):
        get_all = getattr(response.headers, "get_all", None)
        raw = get_all("Set-Cookie") if get_all else response.headers.get_all("Set-Cookie")
        for header in raw or []:
            name, _, rest = header.partition("=")
            value = rest.split(";", 1)[0]
            if name.strip():
                self._cookies[name.strip()] = value.strip()

    def _request(self, path, *, data=None, referer=None):
        url = self._absolute(path)
        body = urllib.parse.urlencode(data).encode() if data is not None else None
        headers = {"User-Agent": _USER_AGENT, "Accept": "application/json, text/html"}
        if self._cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in self._cookies.items())
        csrf = self._cookies.get("csrftoken")
        if data is not None and csrf:
            headers["X-CSRFToken"] = csrf
        if referer:
            headers["Referer"] = self._absolute(referer)
        req = urllib.request.Request(
            url, data=body, headers=headers, method="POST" if data else "GET"
        )
        try:
            with self._opener.open(req, timeout=self._timeout) as resp:
                text = resp.read().decode("utf-8", errors="replace")
                self._store_cookies(resp)
                status = getattr(resp, "status", None) or resp.getcode()
        except OSError as exc:  # URLError/HTTPError/timeout all subclass OSError
            raise CatigoalError(f"CatiGoal request to {url} failed: {exc}") from exc
        return status, text

    # --- auth -------------------------------------------------------------

    def login(self, username, password):
        """Establish an authenticated session. Raises CatigoalAuthError on
        failure (no sessionid cookie after the credential POST)."""
        if not username or not password:
            raise CatigoalAuthError("CatiGoal username/password are not configured.")
        _status, text = self._request("/webapp/login/", referer="/webapp/login/")
        csrf = self._cookies.get("csrftoken")
        if not csrf:
            match = _CSRF_INPUT_RE.search(text)
            csrf = match.group(1) if match else None
        if not csrf:
            raise CatigoalAuthError("Could not obtain a CSRF token from the login page.")
        # The login POST needs the token in the form body too (Django checks the
        # cookie against either the header or this field).
        self._cookies.setdefault("csrftoken", csrf)
        self._request(
            "/webapp/login/",
            data={
                "csrfmiddlewaretoken": csrf,
                "username": username,
                "password": password,
                "next": "",
            },
            referer="/webapp/login/",
        )
        if "sessionid" not in self._cookies:
            raise CatigoalAuthError("Login failed: CatiGoal returned no sessionid cookie.")
        return self

    @property
    def is_authenticated(self):
        return "sessionid" in self._cookies

    # --- writes -----------------------------------------------------------

    def update_match_result(self, payload):
        """POST a match-result update. ``payload`` comes from
        :func:`build_match_update_payload`. Returns (status, body)."""
        return self._request("/webapp/match/update/", data=payload, referer="/webapp/matchtable/")


def build_match_update_payload(*, match_number, home_goals, away_goals, home_points, away_points):
    """Assemble the ``/webapp/match/update/`` form fields for one match.

    UNVERIFIED CONTRACT (see module docstring): field names mirror the public
    read feed (``goals1``/``goals2``/``points1``/``points2``) keyed by
    ``match_number`` (the identifier CatiGoal's ``/webapp/match/list/`` returns).
    This is the ONE place to fix once a real match-update request is captured.
    """
    return {
        "match_number": match_number,
        "goals1": home_goals,
        "goals2": away_goals,
        "points1": home_points,
        "points2": away_points,
    }

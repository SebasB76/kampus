"""Read-only Moodle client, on the web services the official Moodle app uses (`moodle_mobile_app`).

Moodle takes every web-service call as a POST carrying the function's name, so the verb cannot
keep this client read-only the way GET does for Canvas: `READ_FUNCTIONS` does. A function outside
that list is never sent. Each one is declared `'type' => 'read'` by Moodle itself, and none of them
marks anything as read or seen (`mod_forum_view_forum_discussion` does that, and is not here).

The token is the student's own, the one the Moodle app would hold. It travels in the POST body, never in a
URL, and only to the university's host: redirects are not followed with it.

No token is needed for `public_config`, which is how `kampus login --url` tells a Moodle from a Canvas, nor
for the two ways to get one: `request_token` (username and password, exchanged once and never kept)
and `pasted_token` (what the browser hands over after an SSO login, through Moodle's app launch page).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode, urljoin, urlsplit

import requests

from kampus.canvas import MAX_RETRIES, USER_AGENT, CanvasError, InvalidTokenError, ThrottledError

log = logging.getLogger(__name__)

SERVICE = "moodle_mobile_app"
LOGIN_FORM, LOGIN_BROWSER, LOGIN_EMBEDDED_BROWSER = 1, 2, 3  # tool_mobile's `typeoflogin`
TIMEOUT = 30.0
MAX_REDIRECTS = 3

READ_FUNCTIONS = frozenset({
    "core_webservice_get_site_info",
    "core_user_get_users_by_field",
    "core_enrol_get_users_courses",
    "core_course_get_courses_by_field",
    "core_course_get_contents",
    "core_calendar_get_calendar_events",
    "gradereport_user_get_grade_items",
    "mod_assign_get_assignments",
    "mod_assign_get_submission_status",
    "mod_quiz_get_quizzes_by_courses",
    "mod_quiz_get_user_attempts",
    "mod_forum_get_forums_by_courses",
    "mod_forum_get_forum_discussions",
    "mod_forum_get_discussion_posts",
    "core_message_get_conversations",
    "core_message_get_conversation_messages",
    "message_popup_get_popup_notifications",
})

# What Moodle answers when this student may not see something: a hidden gradebook, a course they left.
HIDDEN_CODES = frozenset({
    "nopermissions", "nopermission", "accessexception", "requireloginerror", "notingroup", "coursehidden",
    "invalidcourseid", "invalidcoursemodule", "invalidrecord", "invalidrecordunknown", "errorcoursecontextnotvalid",
    "notavailable", "cannotviewreport", "usernotincourse",
})


class MoodleClient:
    def __init__(self, base_url: str, token: str, *, timeout: float = TIMEOUT, sleep=time.sleep,
                 interval: float = 0.0, before_request: Callable[[], None] | None = None):
        self.base_url = base_url.rstrip("/")
        self._host = urlsplit(self.base_url).netloc
        self._token = token
        self._timeout = timeout
        self._sleep = sleep
        self._interval = interval
        self._last = 0.0
        self._before_request = before_request
        self._session = requests.Session()
        self._session.headers.update({"User-Agent": USER_AGENT})
        self.requests_made = 0

    def call(self, function: str, params: dict | None = None) -> Any:
        if function not in READ_FUNCTIONS:
            raise CanvasError(f"{function} is not one of the allowed reads; not sent.")
        data = {**_flatten(params or {}), "wstoken": self._token, "wsfunction": function, "moodlewsrestformat": "json"}
        resp = self._post(f"{self.base_url}/webservice/rest/server.php", data)
        try:
            answer = resp.json()
        except ValueError as exc:
            raise CanvasError(f"Moodle didn't answer JSON for {function}") from exc
        if isinstance(answer, dict) and answer.get("exception"):
            raise _error(answer, function)
        return answer

    def download(self, url: str, dest: Path, *, max_bytes: int) -> int:
        """Download a file to `dest`; returns the size written. The token goes only to the university's host: a
        file kept elsewhere (a repository link) is fetched from there without it."""
        if urlsplit(url).netloc != self._host:
            raise CanvasError(f"Not the LMS's address, not requested: {url}")
        resp = self._post(url, {"token": self._token}, stream=True, redirects=True)
        tmp = dest.with_name(dest.name + ".part")
        size = 0
        try:
            if resp.headers.get("Content-Type", "").startswith("application/json"):
                body = resp.content  # Moodle refuses a download with a JSON error and a 200
                refusal = _refusal(body)
                if refusal:
                    raise _error(refusal, dest.name)
                chunks = [body]
            else:
                chunks = resp.iter_content(chunk_size=65536)
            dest.parent.mkdir(parents=True, exist_ok=True)
            with tmp.open("wb") as fh:
                for chunk in chunks:
                    size += len(chunk)
                    if size > max_bytes:
                        raise CanvasError(f"Archivo demasiado grande: {dest.name}")
                    fh.write(chunk)
            tmp.replace(dest)
        except (requests.RequestException, OSError) as exc:
            raise CanvasError(f"Couldn't download {dest.name}: {exc}") from exc
        finally:
            resp.close()
            tmp.unlink(missing_ok=True)
        return size

    def _post(self, url: str, data: dict, *, stream: bool = False, redirects: bool = False) -> requests.Response:
        if self._before_request:
            self._before_request()
        delay = 1.0
        for attempt in range(MAX_RETRIES + 1):
            if self._interval > 0:
                self._sleep(max(0.0, self._last + self._interval - time.monotonic()))
                self._last = time.monotonic()
            try:
                resp = self._send(url, data, stream, redirects)
            except requests.RequestException as exc:
                if attempt == MAX_RETRIES:
                    raise CanvasError(f"Couldn't connect to the LMS: {exc}") from exc
                self._sleep(delay)
                delay = min(delay * 2, 60)
                continue
            self.requests_made += 1
            if resp.status_code == 429 or resp.status_code >= 500:
                if attempt == MAX_RETRIES:
                    break
                retry_after = resp.headers.get("Retry-After")
                wait = float(retry_after) if retry_after and retry_after.replace(".", "", 1).isdigit() else delay
                log.warning("Moodle answered %s; waiting %.1fs", resp.status_code, wait)
                resp.close()
                self._sleep(wait)
                delay = min(delay * 2, 60)
                continue
            if resp.status_code >= 400:
                raise CanvasError(f"Moodle answered {resp.status_code} for {urlsplit(url).path}", resp.status_code)
            if resp.status_code >= 300:
                raise CanvasError(f"Moodle redirects {urlsplit(url).path} elsewhere; run `kampus login` with "
                                  "the address you open in your browser.", resp.status_code)
            return resp
        if resp.status_code == 429:
            raise ThrottledError(f"the LMS keeps asking to slow down ({resp.status_code})", 429)
        raise CanvasError(f"Moodle keeps failing ({resp.status_code}) for {urlsplit(url).path}", resp.status_code)

    def _send(self, url: str, data: dict, stream: bool, redirects: bool) -> requests.Response:
        resp = self._session.post(url, data=data, timeout=self._timeout, stream=stream, allow_redirects=False)
        for _ in range(MAX_REDIRECTS if redirects else 0):
            target = resp.headers.get("Location")
            if not resp.is_redirect or not target:
                break
            resp.close()
            target = urljoin(url, target)
            if urlsplit(target).netloc == self._host:
                url, resp = target, self._session.post(target, data=data, timeout=self._timeout, stream=stream,
                                                       allow_redirects=False)
            else:
                resp = requests.get(target, headers={"User-Agent": USER_AGENT}, timeout=self._timeout, stream=stream)
        return resp


def _flatten(params: dict, prefix: str = "") -> dict[str, Any]:
    """{'events': {'courseids': [5, 7]}} → {'events[courseids][0]': 5, 'events[courseids][1]': 7}, as Moodle's
    REST protocol reads arrays."""
    flat: dict[str, Any] = {}
    for key, value in params.items():
        name = f"{prefix}[{key}]" if prefix else str(key)
        if isinstance(value, dict):
            flat.update(_flatten(value, name))
        elif isinstance(value, (list, tuple)):
            flat.update(_flatten(dict(enumerate(value)), name))
        elif isinstance(value, bool):
            flat[name] = int(value)
        else:
            flat[name] = value
    return flat


def _refusal(body: bytes) -> dict | None:
    try:
        answer = json.loads(body)
    except ValueError:
        return None
    return answer if isinstance(answer, dict) and answer.get("errorcode") else None


def _error(answer: dict, what: str) -> CanvasError:
    code = str(answer.get("errorcode") or "")
    message = str(answer.get("message") or answer.get("error") or code)
    if code == "invalidtoken" or code == "accessexception" and "token" in message.lower():
        return InvalidTokenError("The Moodle token is invalid or expired. Run `kampus login`.", 401)
    if code == "sitemaintenance":
        return CanvasError("Moodle is under maintenance; try again later.", 503)
    hidden = code in HIDDEN_CODES or code.startswith("nopermission")
    return CanvasError(f"Moodle didn't give {what}: {message}", 403 if hidden else 400)


# -- without a token --------------------------------------------------------------------------------


def public_config(base_url: str) -> dict | None:
    """What a Moodle says about itself to anyone, the call its app makes before any login: name, address, whether
    the app's web services are on, and how its users log in. None when the address does not answer as a Moodle."""
    call = "tool_mobile_get_public_config"
    try:
        resp = requests.post(f"{base_url.rstrip('/')}/lib/ajax/service-nologin.php", params={"info": call},
                             json=[{"index": 0, "methodname": call, "args": {}}],
                             headers={"User-Agent": USER_AGENT}, timeout=15, allow_redirects=False)
    except requests.RequestException as exc:
        raise CanvasError(f"Couldn't connect to {urlsplit(base_url).netloc} ({type(exc).__name__}).") from exc
    try:
        answer = resp.json()
    except ValueError:
        return None
    first = answer[0] if isinstance(answer, list) and answer else None
    data = first.get("data") if isinstance(first, dict) and not first.get("error") else None
    return data if isinstance(data, dict) and data.get("wwwroot") else None


def launch_url(base_url: str, site: dict, passport: str) -> str:
    """The page that hands a logged-in browser the app's token. `confirmed` makes Moodle show it as a link the
    student can copy; without it the browser is sent to an address only a phone understands."""
    page = str(site.get("launchurl") or "")
    if urlsplit(page).netloc != urlsplit(base_url).netloc:
        page = f"{base_url.rstrip('/')}/admin/tool/mobile/launch.php"
    return page + "?" + urlencode({"service": SERVICE, "passport": passport, "urlscheme": "moodlemobile",
                                   "confirmed": 1})


def request_token(base_url: str, username: str, password: str) -> str:
    """Exchange a username and password for the app's token (`login/token.php`). The password is used here and
    nowhere else."""
    try:
        resp = requests.post(f"{base_url.rstrip('/')}/login/token.php",
                             data={"username": username, "password": password, "service": SERVICE},
                             headers={"User-Agent": USER_AGENT}, timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException as exc:
        raise CanvasError(f"Couldn't connect to Moodle ({type(exc).__name__}).") from None
    try:
        answer = resp.json()
    except ValueError:
        raise CanvasError("Moodle didn't answer JSON when asked for the token; check the address.") from None
    token = answer.get("token") if isinstance(answer, dict) else None
    if token:
        return str(token)
    code = answer.get("errorcode") if isinstance(answer, dict) else None
    if code == "invalidlogin":
        raise CanvasError("Moodle didn't accept that username and password. If you sign in with Google, Microsoft or "
                          "your university account, run `kampus login` without `--username`.")
    reason = (answer.get("error") if isinstance(answer, dict) else None) or "it gave no token"
    raise CanvasError(f"Moodle didn't hand over the token: {reason}")


def pasted_token(text: str, *, base_url: str | None = None, passport: str | None = None) -> str:
    """The token inside what the student pasted: the launch page's `moodlemobile://token=…` link (base64 of
    `signature:::token[:::private token]`), or a token as it is. With `passport`, the signature must be this
    site's answer to this very launch."""
    text = text.strip()
    if "token=" not in text:
        if not text or " " in text:
            raise CanvasError("No token received.")
        return text
    try:
        parts = base64.b64decode(text.split("token=", 1)[1].split("&")[0].strip(), validate=True).decode().split(":::")
    except (binascii.Error, UnicodeDecodeError):
        parts = []
    if len(parts) < 2 or not parts[1]:
        raise CanvasError("That address carries no Moodle token; copy all of it, from `moodlemobile://`.")
    if passport and parts[0] != hashlib.md5(f"{(base_url or '').rstrip('/')}{passport}".encode(), usedforsecurity=False).hexdigest():
        raise CanvasError("That address is from another attempt or another Moodle; open the one just given again.")
    return parts[1]

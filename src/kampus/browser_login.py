"""`kampus login --browser`: the Moodle app's token from a browser window where the student signs in themselves.

On a Moodle that signs students in with their university account (Google, Microsoft, SAML, CAS), the app's token
comes from `admin/tool/mobile/launch.php` once the browser is signed in: the page sends the browser to
`moodlemobile://token=…`, or shows it as a link. Instead of having the student copy that link, kampus opens a
browser of the Chromium family (Chrome, Chromium, Brave, Edge) with a fresh, temporary profile, sends it to the
launch page and watches only that page's answer through the DevTools protocol:

- The student signs in in the browser window. Their password, codes and cookies stay in the browser: kampus reads
  nothing but the launch page's answer, and the temporary profile is deleted at the end.
- The protocol runs over a pipe (`--remote-debugging-pipe`), not a port, so no other program on the computer can
  attach to the browser while it is open.
- The token's signature must be this site's answer to this very launch (a random passport), as with a pasted link.
- The browser shows «you can close this window» instead of offering to open an app that isn't there.

`KAMPUS_BROWSER` names the browser to use; `KAMPUS_BROWSER_ARGS` adds arguments to it (the tests run it headless).
"""

from __future__ import annotations

import base64
import fcntl
import html
import json
import os
import platform
import re
import secrets
import select
import shlex
import shutil
import subprocess
import tempfile
import time
from collections import deque
from pathlib import Path
from urllib.parse import urlsplit

from kampus import moodle
from kampus.canvas import CanvasError

WAIT = 15 * 60  # seconds the student has to sign in
SHOW_DONE = 2.0  # seconds the window shows that it's done
LINK = re.compile(r"\b[a-z][a-z0-9+.-]*://token=[A-Za-z0-9+/=]+")
CANDIDATES = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "brave", "brave-browser",
              "microsoft-edge", "microsoft-edge-stable")
MAC_APPS = ("Google Chrome", "Chromium", "Brave Browser", "Microsoft Edge")
DONE_PAGE = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>kampus</title></head>
<body style="font-family: system-ui, sans-serif; background: #000; color: #f5f5f5; display: grid;
place-items: center; height: 100vh; margin: 0"><main style="max-width: 32rem; padding: 24px">
<h1 style="font-weight: 500">kampus is signed in to {host}</h1>
<p style="color: #a3a3a3">This window closes by itself. Your password never went through kampus.</p></main></body></html>"""


class BrowserError(CanvasError):
    pass


def find_browser() -> str:
    chosen = os.environ.get("KAMPUS_BROWSER")
    if chosen:
        path = shutil.which(chosen)
        if not path:
            raise BrowserError(f"KAMPUS_BROWSER names {chosen}, which isn't there.")
        return path
    for name in CANDIDATES:
        if path := shutil.which(name):
            return path
    if platform.system() == "Darwin":
        for app in MAC_APPS:
            path = Path("/Applications") / f"{app}.app" / "Contents" / "MacOS" / app
            if path.exists():
                return str(path)
    raise BrowserError("`--browser` needs Chrome, Chromium, Brave or Edge (Firefox and Safari can't be driven this "
                       "way). Without one, run `kampus login` without `--browser` and copy the link by hand.")


class _Pipe:
    """The DevTools protocol over the browser's pipe: JSON messages, each ended by a NUL byte."""

    def __init__(self, read_fd: int, write_fd: int):
        self.read_fd, self.write_fd = read_fd, write_fd
        self.buffer = b""
        self.events: deque[dict] = deque()
        self.next_id = 0

    def _read(self, deadline: float) -> dict:
        while b"\0" not in self.buffer:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError
            ready, _, _ = select.select([self.read_fd], [], [], min(left, 1.0))
            if ready:
                chunk = os.read(self.read_fd, 1 << 16)
                if not chunk:
                    raise EOFError
                self.buffer += chunk
        message, self.buffer = self.buffer.split(b"\0", 1)
        return json.loads(message)

    def send(self, method: str, params: dict | None = None, session: str | None = None) -> int:
        """Send a command without waiting for its answer (which comes, and is dropped, among the events)."""
        self.next_id += 1
        message = {"id": self.next_id, "method": method, "params": params or {}}
        if session:
            message["sessionId"] = session
        os.write(self.write_fd, json.dumps(message).encode() + b"\0")
        return self.next_id

    def call(self, method: str, params: dict | None = None, session: str | None = None, timeout: float = 30) -> dict:
        sent = self.send(method, params, session)
        deadline = time.monotonic() + timeout
        while True:
            reply = self._read(deadline)
            if reply.get("id") == sent:
                if "error" in reply:
                    raise BrowserError(f"The browser refused {method}: {reply['error'].get('message')}")
                return reply.get("result") or {}
            if "method" in reply:
                self.events.append(reply)

    def event(self, deadline: float) -> dict:
        return self.events.popleft() if self.events else self._read(deadline)


def _start(browser: str, profile: str) -> tuple[subprocess.Popen, _Pipe]:
    to_browser_r, to_browser_w = os.pipe()
    from_browser_r, from_browser_w = os.pipe()

    def wire():  # in the child: the browser reads commands on fd 3 and writes on fd 4 (inheritable, as dup2 makes
        # them); every other descriptor of ours is non-inheritable and closes on exec
        a = fcntl.fcntl(to_browser_r, fcntl.F_DUPFD, 10)  # above 4 first, so neither end overwrites the other
        b = fcntl.fcntl(from_browser_w, fcntl.F_DUPFD, 10)
        os.dup2(a, 3)
        os.dup2(b, 4)
        os.close(a)
        os.close(b)

    args = [browser, f"--user-data-dir={profile}", "--remote-debugging-pipe", "--no-first-run",
            "--no-default-browser-check", "--disable-default-apps", "--disable-sync",
            *shlex.split(os.environ.get("KAMPUS_BROWSER_ARGS", "")), "about:blank"]
    try:
        proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, preexec_fn=wire, close_fds=False,
                                env={**os.environ, "TMPDIR": profile})
    except OSError as exc:
        raise BrowserError(f"Couldn't start {Path(browser).name} ({exc.strerror or exc}).") from None
    finally:
        os.close(to_browser_r)
        os.close(from_browser_w)
    return proc, _Pipe(from_browser_r, to_browser_w)


def _profile_dir() -> str:
    """A fresh profile, on a short path: the browser puts a Unix socket inside (its TMPDIR is pointed there, so all it
    leaves goes with the profile), and a socket's path can't pass about 100 bytes."""
    base = tempfile.gettempdir()
    if len(base) > 40 and os.path.isdir("/tmp") and os.access("/tmp", os.W_OK):
        base = "/tmp"
    return tempfile.mkdtemp(prefix="kampus-login-", dir=base)


def _first_page(pipe: _Pipe) -> str:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        pages = [t for t in pipe.call("Target.getTargets")["targetInfos"] if t["type"] == "page"]
        if pages:
            return pages[0]["targetId"]
        time.sleep(0.2)
    raise BrowserError("The browser opened no window.")


def _header(headers: list[dict], name: str) -> str:
    return next((h["value"] for h in headers if h["name"].lower() == name), "")


def token(base_url: str, site: dict, *, say=print) -> str:
    """The app's token, once the student has signed in in the browser window this opens."""
    browser = find_browser()
    passport = secrets.token_hex(8)
    launch = moodle.launch_url(base_url, site, passport)
    page = launch.split("?", 1)[0]
    host = urlsplit(base_url).netloc
    profile = _profile_dir()
    proc, pipe = _start(browser, profile)
    try:
        target = _first_page(pipe)
        session = pipe.call("Target.attachToTarget", {"targetId": target, "flatten": True})["sessionId"]
        pipe.call("Fetch.enable", {"patterns": [{"urlPattern": page.replace("*", r"\*").replace("?", r"\?") + "*",
                                                  "requestStage": "Response"}]}, session)
        pipe.send("Page.navigate", {"url": launch}, session)  # it answers once the page commits: after we let it
        say(f"A {Path(browser).name} window opened on {host}: sign in there as you always do. kampus waits for "
            "Moodle to hand the app's token to that window (it never sees your password).")
        return _wait(pipe, session, base_url, passport, host)
    except EOFError:
        raise BrowserError("The browser was closed before Moodle handed over the token.") from None
    except (TimeoutError, OSError):
        raise BrowserError("The browser stopped answering; run `kampus login --browser` again.") from None
    finally:
        try:
            pipe.call("Browser.close", timeout=5)
        except (BrowserError, EOFError, TimeoutError, OSError):
            pass
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        os.close(pipe.read_fd)
        os.close(pipe.write_fd)
        shutil.rmtree(profile, ignore_errors=True)


def _wait(pipe: _Pipe, session: str, base_url: str, passport: str, host: str) -> str:
    deadline = time.monotonic() + WAIT
    while True:
        try:
            event = pipe.event(deadline)
        except TimeoutError:
            raise BrowserError(f"No sign-in after {WAIT // 60} minutes; run `kampus login --browser` again.") from None
        if event.get("method") != "Fetch.requestPaused" or event.get("sessionId") != session:
            continue
        paused = event["params"]
        request_id, status = paused["requestId"], paused.get("responseStatusCode") or 0
        if 300 <= status < 400:
            found = LINK.search(_header(paused.get("responseHeaders") or [], "location"))
            if found is None:  # on its way to the sign-in page
                pipe.call("Fetch.continueRequest", {"requestId": request_id}, session)
                continue
        else:
            found = None
            if 200 <= status < 300:
                body = pipe.call("Fetch.getResponseBody", {"requestId": request_id}, session)
                text = (base64.b64decode(body["body"]).decode("utf-8", "replace") if body.get("base64Encoded")
                        else body.get("body", ""))
                found = LINK.search(html.unescape(text))
            if found is None:  # the launch page's last word, and no token in it: Moodle refuses
                pipe.call("Fetch.continueRequest", {"requestId": request_id}, session)
                raise BrowserError(f"{host}'s app launch page answered without a token (HTTP {status}): this Moodle "
                                   "doesn't let the app sign in through the browser. If you have a Moodle username "
                                   "and password, use `kampus login --username`.")
        value = moodle.pasted_token(found[0], base_url=base_url, passport=passport)
        done = DONE_PAGE.format(host=html.escape(host)).encode()
        pipe.call("Fetch.fulfillRequest", {"requestId": request_id, "responseCode": 200, "body":
                                           base64.b64encode(done).decode(), "responseHeaders": [
                                               {"name": "Content-Type", "value": "text/html; charset=utf-8"}]}, session)
        time.sleep(SHOW_DONE)  # the window says it's done before it closes
        return value

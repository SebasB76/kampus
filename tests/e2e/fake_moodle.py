"""A local Moodle that serves the synthetic fixtures under fixtures/moodle/ the way a real one answers its mobile
app (checked against Moodle 5.3's public demo site):

- `lib/ajax/service-nologin.php` gives the public config to anyone;
- `login/token.php` trades the student's user and password for the app's token, always the same one;
- `admin/tool/mobile/launch.php` shows a logged-in browser the `moodlemobile://token=…` link, on a site whose
  users log in through the browser (and answers «Plugin not enabled» on one that uses the app's own form); with
  `launch="redirect"` it sends the browser there instead, under the university's own scheme, as a Moodle with
  `forcedurlscheme` does when the launch isn't «confirmed». A browser not signed in is sent to `login/index.php`,
  which stands in for the university's single sign-on: its page posts the student's credentials by itself, as an
  identity provider where they are already signed in does, and sets the session (`browser_signins` counts them);
- `webservice/rest/server.php` answers a function by name, with errors as JSON under a 200;
- `webservice/pluginfile.php` hands out files to whoever sends the token.

It keeps what a test needs to judge kampus: every function asked for (`calls`), the token seen in an address instead
of a request body (`tokens_in_urls`), and anything that reached `elsewhere`, the same server under another
host name, carrying the token (`leaks`). One file lives there: the Moodle redirects to it, as a repository link does.
"""

from __future__ import annotations

import base64
import hashlib
import json
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qsl, quote, unquote, urlsplit

import requests

FIXTURES = Path(__file__).parent / "fixtures"
USER, PASSWORD = "estudiante", "clave-e2e-sintetica"
TOKEN, PRIVATE_TOKEN = "0123456789abcdef0123456789abcdef", "privado" * 8
SESSION = "sesion-de-navegador-e2e"
LOGIN_FORM, LOGIN_BROWSER = 1, 2
STORED = {"guia-de-estudio.pdf": "taller-2-especificacion.pdf"}  # served name → file under fixtures/files
IN_REPOSITORY = "lectura-repositorio.pdf"
ARGUMENT = ("courseid", "assignid", "forumid", "discussionid", "quizid", "convid")
EMPTY = {"mod_assign_get_submission_status": {"lastattempt": {"submissionsenabled": True, "graded": False},
                                              "warnings": []},
         "mod_forum_get_forum_discussions": {"discussions": [], "warnings": []},
         "mod_quiz_get_user_attempts": {"attempts": [], "warnings": []}}


class FakeMoodle:
    def __init__(self, *, folder: str = "", login: int = LOGIN_FORM, mobile: bool = True,
                 profile_timezone: str = "America/Lima", launch: str = "page"):
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self.httpd.owner = self
        port = self.httpd.server_address[1]
        self.host = f"http://127.0.0.1:{port}"
        self.folder = folder
        self.base = self.host + folder
        self.elsewhere = f"http://localhost:{port}"
        self.login, self.mobile, self.profile_timezone, self.launch = login, mobile, profile_timezone, launch
        self.browser_signins = 0
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.lock = threading.Lock()
        self.tokens = {TOKEN}
        self.calls: list[str] = []
        self.tokens_in_urls: list[str] = []
        self.leaks: list[str] = []

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.httpd.shutdown()
        self.httpd.server_close()

    def launch_link(self, launch_url: str) -> str:
        """What the student copies from the launch page in a browser where they are logged in."""
        page = requests.get(launch_url, cookies={"MoodleSession": SESSION}, timeout=10)
        assert page.status_code == 200, f"{page.status_code}: {page.text[:200]}"
        return page.text.split('id="launchapp" href="', 1)[1].split('"', 1)[0]

    def public_config(self) -> dict:
        return {"wwwroot": self.base, "httpswwwroot": self.base, "sitename": "Universidad Moodle de Ejemplo",
                "enablewebservices": int(self.mobile), "enablemobilewebservice": int(self.mobile),
                "maintenanceenabled": 0, "typeoflogin": self.login,
                "launchurl": f"{self.base}/admin/tool/mobile/launch.php", "warnings": []}

    def answer(self, function: str, params: dict):
        folder = FIXTURES / "moodle"
        argument = next((params[name] for name in ARGUMENT if name in params), None)
        path = folder / function / f"{argument}.json" if (folder / function).is_dir() else folder / f"{function}.json"
        if not path.is_file():
            return EMPTY.get(function, {"exception": "dml_missing_record_exception",
                                        "errorcode": "invalidrecordunknown",
                                        "message": "Can't find data record in database."})
        return json.loads(path.read_text(encoding="utf-8").replace("{{BASE}}", self.base)
                          .replace("{{ELSEWHERE}}", self.elsewhere).replace("{{TIMEZONE}}", self.profile_timezone))


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    @property
    def moodle(self) -> FakeMoodle:
        return self.server.owner

    def _send(self, status: int, body: bytes, content_type="application/json; charset=utf-8", headers=None):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data, status: int = 200):
        self._send(status, json.dumps(data, ensure_ascii=False).encode())

    def _page(self, status: int, text: str):
        self._send(status, f"<!DOCTYPE html><html><body>{text}</body></html>".encode(), "text/html; charset=utf-8")

    def _refuse(self, key: str = "exception"):
        """Moodle's answer to a token it does not know: a 200 with the error inside."""
        self._json({key: "Invalid token - token not found" if key == "error" else "core\\exception\\moodle_exception",
                    "errorcode": "invalidtoken", "message": "Invalid token - token not found"})

    def do_GET(self):
        self._serve(b"")

    def do_POST(self):
        self._serve(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    def do_PUT(self):
        self._page(405, "solo lectura")

    do_PATCH = do_DELETE = do_PUT

    def _serve(self, body: bytes):
        moodle, url = self.moodle, urlsplit(self.path)
        query = dict(parse_qsl(url.query))
        if any(token in self.path for token in moodle.tokens):
            with moodle.lock:
                moodle.tokens_in_urls.append(url.path)
        if self.headers.get("Host", "").startswith("localhost"):
            return self._elsewhere(url.path, body)
        if not url.path.startswith(moodle.folder + "/"):
            return self._page(404, "Not Found")
        path = url.path[len(moodle.folder):]
        if path == "/lib/ajax/service-nologin.php":
            if query.get("info") != "tool_mobile_get_public_config":
                return self._json([{"error": True, "exception": {"errorcode": "servicenotavailable"}}])
            return self._json([{"error": False, "data": moodle.public_config()}])
        form = dict(parse_qsl(body.decode(), keep_blank_values=True))
        if path == "/login/token.php":
            return self._token(form)
        if path == "/admin/tool/mobile/launch.php":
            return self._launch(query)
        if path == "/login/index.php":
            return self._signin(query, form)
        if path == "/webservice/rest/server.php":
            return self._function(form)
        if path.startswith("/webservice/pluginfile.php/"):
            return self._file(path, form.get("token") or query.get("token"))
        return self._page(404, "Not Found")

    def _token(self, form: dict):
        moodle = self.moodle
        if not moodle.mobile:
            return self._json({"error": "Web services must be enabled in Advanced features.",
                               "errorcode": "enablewsdescription"})
        if (form.get("username"), form.get("password"), form.get("service")) != (USER, PASSWORD, "moodle_mobile_app"):
            return self._json({"error": "Invalid login, please try again", "errorcode": "invalidlogin"})
        self._json({"token": TOKEN, "privatetoken": PRIVATE_TOKEN})

    def _launch(self, query: dict):
        moodle = self.moodle
        if moodle.login == LOGIN_FORM:
            return self._page(404, "Plugin not enabled or configured.")
        if f"MoodleSession={SESSION}" not in self.headers.get("Cookie", ""):
            back = quote(f"{moodle.host}{self.path}", safe="")
            return self._send(303, b"", headers={"Location": f"{moodle.base}/login/index.php?wantsurl={back}"})
        signature = hashlib.md5(f"{moodle.base}{query.get('passport', '')}".encode()).hexdigest()
        packed = base64.b64encode(f"{signature}:::{TOKEN}:::{PRIVATE_TOKEN}".encode()).decode()
        if moodle.launch == "redirect":
            return self._send(303, b"", headers={"Location": f"miuniversidad://token={packed}"})
        self._page(200, f'<a id="launchapp" href="{query.get("urlscheme", "moodlemobile")}://token={packed}">'
                        "Click here if the app does not open automatically.</a>"
                        "<script>window.onload = function () { document.getElementById('launchapp').click(); };"
                        "</script>")

    def _signin(self, query: dict, form: dict):
        """The university's single sign-on, where the student is already signed in: it posts back by itself."""
        moodle = self.moodle
        if self.command == "GET":
            wants = escape(query.get("wantsurl", ""), quote=True)
            return self._page(200, f'<form method="post"><input type="hidden" name="username" value="{USER}">'
                                   f'<input type="hidden" name="password" value="{PASSWORD}">'
                                   f'<input type="hidden" name="wantsurl" value="{wants}"></form>'
                                   "<script>document.forms[0].submit();</script>")
        if (form.get("username"), form.get("password")) != (USER, PASSWORD):
            return self._page(403, "Invalid login")
        with moodle.lock:
            moodle.browser_signins += 1
        wants = form.get("wantsurl", "")
        if not wants.startswith(moodle.base + "/"):
            wants = f"{moodle.base}/my/"
        self._send(303, b"", headers={"Location": wants, "Set-Cookie": f"MoodleSession={SESSION}; Path=/; HttpOnly"})

    def _function(self, form: dict):
        moodle = self.moodle
        if form.get("wstoken") not in moodle.tokens:
            return self._refuse()
        function = form.get("wsfunction", "")
        with moodle.lock:
            moodle.calls.append(function)
        if function == "core_enrol_get_users_courses" and form.get("userid") != "7":
            return self._json({"exception": "required_capability_exception", "errorcode": "nopermissions",
                               "message": "No permissions to view another user's courses"})
        self._json(moodle.answer(function, form))

    def _file(self, path: str, token: str | None):
        moodle = self.moodle
        if token not in moodle.tokens:
            return self._refuse("error")
        name = unquote(path.rsplit("/", 1)[1])
        if name == IN_REPOSITORY:
            return self._send(307, b"", headers={"Location": f"{moodle.elsewhere}/almacen/{name}"})
        stored = FIXTURES / "files" / STORED.get(name, name)
        if not stored.is_file():
            return self._page(404, "File not found")
        self._send(200, stored.read_bytes(), "application/octet-stream")

    def _elsewhere(self, path: str, body: bytes):
        moodle = self.moodle
        seen = f"{self.path}\n{self.headers}\n{body.decode(errors='replace')}"
        if any(token in seen for token in moodle.tokens | {TOKEN}):
            with moodle.lock:
                moodle.leaks.append(path)
        if path == f"/almacen/{IN_REPOSITORY}" and self.command == "GET":
            return self._send(200, (FIXTURES / "files" / "capitulo-3-derivadas.pdf").read_bytes(), "application/pdf")
        self._page(404, "Not Found")

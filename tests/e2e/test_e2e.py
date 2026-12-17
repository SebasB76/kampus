"""The student's path through the installed `kampus` command, against a local Canvas (fake_canvas.py).

`test_student_path`, at a university whose Canvas kills tokens after an hour (ESPOL's):

1. `login` takes a hand-made token, verifies it and starts the renewal chain.
2. `assignments`, `grades`, `files download` and `search` answer in JSON with English keys.
3. `renew` leaves a fresh token alone, replaces one 45 minutes old and drops the hand-made one once the LMS
   refuses it; reads keep working with the successor.
4. `mcp` answers the handshake, lists its tools and runs one over stdio.
5. When the LMS refuses the current token, `renew` and `status` say the chain was cut, and a new `login`
   revives it; `logout` deletes the chain's tokens from the LMS and the token file.
Canvas only ever sees GETs, plus the token endpoints.

`test_any_university`, at a university kampus has no pack for: nothing answers before `login`; `login --university`
finds its Canvas in the school directory (and lists the matches when the words fit several), keeps the hand-made
token as it is, takes the time zone from the student's Canvas profile and creates no token; reads and the MCP
server work, `renew` has nothing to do, and `logout` revokes that one token.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from fake_canvas import FakeCanvas

CLI = str(Path(sys.executable).parent / "kampus")
T0 = datetime.fromisoformat("2026-09-28T06:30:00-05:00")
MANUAL = "7~manual-e2e-token-xxxxxxxxxxxxxxxx"


def at(minutes: int) -> str:
    return (T0 + timedelta(minutes=minutes)).isoformat()


class Student:
    def __init__(self, tmp: Path, canvas: FakeCanvas, *, token_lifetime_minutes: int | None = None):
        self.home = tmp / "config"
        self.home.mkdir()
        if token_lifetime_minutes:
            (self.home / "config.toml").write_text(
                f'[canvas]\nurl = "{canvas.base}"\ntoken_lifetime_minutes = {token_lifetime_minutes}\n'
                '[general]\ntimezone = "America/Guayaquil"\n', encoding="utf-8")
        self.env = {**os.environ, "KAMPUS_HOME": str(self.home), "KAMPUS_DATA": str(tmp / "data"),
                    "KAMPUS_DIRECTORY": canvas.base, "XDG_CONFIG_HOME": str(tmp / "xdg")}

    def run(self, *args: str, minutes: int = 0, stdin: str = "", ok: bool = True) -> subprocess.CompletedProcess:
        done = subprocess.run([CLI, *args], input=stdin, capture_output=True, text=True, timeout=120,
                              env={**self.env, "KAMPUS_NOW": at(minutes)})
        assert (done.returncode == 0) == ok, f"{args}: {done.returncode}\n{done.stdout}\n{done.stderr}"
        return done

    def json(self, *args: str, minutes: int = 0, stdin: str = "", ok: bool = True):
        return json.loads(self.run(*args, "--json", minutes=minutes, stdin=stdin, ok=ok).stdout)

    def token(self) -> str:
        for line in (self.home / "token.env").read_text(encoding="utf-8").splitlines():
            if line.startswith("CANVAS_TOKEN="):
                return line.split("=", 1)[1]
        raise AssertionError("no CANVAS_TOKEN in token.env")


def test_student_path(tmp_path):
    with FakeCanvas(MANUAL) as canvas:
        s = Student(tmp_path, canvas, token_lifetime_minutes=60)

        done = s.run("login", "--stdin", "--no-schedule", stdin=MANUAL + "\n")
        assert "token verified and saved" in done.stdout, done.stdout
        first = s.token()
        assert first != MANUAL and first.startswith("7~"), "login starts the chain with a successor"
        assert oct((s.home / "token.env").stat().st_mode & 0o777) == "0o600"
        status = s.json("status")
        assert status["token_saved"] and status["renewed_at"] and not status["chain_cut"]

        pending = s.json("assignments")
        assert pending, "the fixtures have pending assignments"
        assert {"course", "assignment", "due", "late", "points", "url"} <= set(pending[0])
        grades = s.json("grades")
        assert grades and {"course", "current_score", "assignments"} <= set(grades[0])
        links = {link["url"]: link["title"] for link in s.json("links")}
        guide = next(title for url, title in links.items() if "1GuiaLaboratorioE2E" in url)
        assert guide == "guía del laboratorio 1", "without the note Canvas adds for screen readers"
        assert not any("campus-anterior" in url for url in links), "an empty anchor nobody sees is not a link"

        files = s.json("files", "--course", "calculo")
        assert any(f["id"] == 5001 for f in files), [f["id"] for f in files]
        downloaded = s.json("files", "download", "5001")
        assert downloaded[0]["local_path"] and Path(downloaded[0]["local_path"]).exists()
        hits = s.json("search", "derivadas")
        assert hits and hits[0]["file"] and hits[0]["page"] and hits[0]["text"]

        assert s.json("renew", minutes=20) == {"renewed": False, "chain_cut": False}
        assert s.token() == first
        canvas.expire(MANUAL)  # ESPOL's hour: the hand-made token dies
        assert s.json("renew", minutes=45)["renewed"]
        second = s.token()
        assert second != first
        s.json("renew", minutes=95)  # past the probe's 70 minutes: the probe was refused, renewal stays on
        assert MANUAL not in (s.home / "token.env").read_text(encoding="utf-8")
        assert s.json("assignments", "--refresh", minutes=95)

        mcp = subprocess.Popen([CLI, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env={**s.env, "KAMPUS_NOW": at(96)})
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                     "params": {"name": "pending_assignments", "arguments": {"course": "calculo"}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                     "params": {"name": "search_material", "arguments": {"query": "derivadas"}}}]
        out, err = mcp.communicate("\n".join(json.dumps(r) for r in requests) + "\n", timeout=120)
        replies = {r["id"]: r for r in map(json.loads, out.splitlines())}
        assert replies[1]["result"]["serverInfo"]["name"] == "kampus"
        names = {t["name"] for t in replies[2]["result"]["tools"]}
        assert {"pending_assignments", "grades", "download_files", "search_material", "read_file"} <= names
        call = replies[3]["result"]
        assert not call["isError"], call
        assert all("due" in a for a in json.loads(call["content"][0]["text"]))
        assert not replies[4]["result"]["isError"] and json.loads(replies[4]["result"]["content"][0]["text"])

        canvas.expire(s.token())  # the computer slept past the hour
        assert s.json("renew", minutes=200, ok=False)["chain_cut"]
        assert s.json("status", minutes=200)["chain_cut"]
        stale = s.run("assignments", minutes=200)
        assert "kampus login" in stale.stderr, "the saved copy answers, and the student learns what to do"

        canvas.mint("7~second-manual-xxxxxxxxxxxxxxxx")
        s.run("login", "--stdin", "--no-schedule", minutes=210, stdin="7~second-manual-xxxxxxxxxxxxxxxx\n")
        assert not s.json("status", minutes=210)["chain_cut"]
        held = [line.split("=", 1)[1] for line in (s.home / "token.env").read_text(encoding="utf-8").splitlines()
                if "=" in line]
        assert s.json("logout", minutes=211)["revoked"] == len(held) >= 1
        assert not (s.home / "token.env").exists()
        assert not set(held) & canvas.valid, "every token this machine held is gone from the LMS"

        others = [w for w in canvas.writes if not w[1].startswith(("/api/v1/users/self/tokens", "/login/oauth2/token"))]
        assert not others, f"only the token endpoints may be written: {others}"


def test_any_university(tmp_path):
    with FakeCanvas(MANUAL) as canvas:
        s = Student(tmp_path, canvas)
        assert "kampus login" in s.run("assignments", ok=False).stderr

        several = s.run("login", "--university", "universidad", "--stdin", stdin=MANUAL + "\n", ok=False)
        assert "Universidad de Ejemplo" in several.stderr and "Universidad del Norte" in several.stderr
        assert "Couldn't find" in s.run("login", "--university", "hogwarts", "--stdin", stdin=MANUAL + "\n",
                                      ok=False).stderr
        assert not (s.home / "token.env").exists()

        done = s.json("login", "--university", "ejemplo", "--stdin", stdin=MANUAL + "\n")
        assert done["university"] == "Universidad de Ejemplo" and done["canvas_url"] == canvas.base, done
        assert done["timezone"] == "America/Bogota" and done["courses"], done
        assert s.token() == MANUAL, "this Canvas keeps tokens until their own expiry: the hand-made one stays"
        status = s.json("status")
        assert status["university"] == "Universidad de Ejemplo" and status["token_saved"]
        assert not status["renews"] and not status["chain_cut"] and status["schedule"] is None

        assert s.json("assignments") and s.json("grades")
        assert s.json("renew", minutes=300) == {"renewed": False, "chain_cut": False, "needed": False}
        assert s.json("assignments", "--refresh", minutes=300) and s.token() == MANUAL

        mcp = subprocess.Popen([CLI, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env={**s.env, "KAMPUS_NOW": at(301)})
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "list_courses", "arguments": {}}}]
        out, _ = mcp.communicate("\n".join(json.dumps(r) for r in requests) + "\n", timeout=120)
        replies = {r["id"]: r for r in map(json.loads, out.splitlines())}
        assert "Universidad de Ejemplo" in replies[1]["result"]["instructions"]
        assert not replies[2]["result"]["isError"] and json.loads(replies[2]["result"]["content"][0]["text"])

        assert not canvas.writes, f"no token is created where none is needed: {canvas.writes}"
        assert s.json("logout", minutes=302)["revoked"] == 1
        assert not canvas.valid and canvas.writes == [("DELETE", "/login/oauth2/token")]

"""A Moodle student's path through the installed `kampus` command, against a local Moodle (fake_moodle.py).

`test_moodle_student_path`, at a Moodle whose users type a user and password:

1. Nothing answers before `login`. `login --url` recognizes the address as a Moodle on its own, trades the user
   and password for the app's token and keeps only the token: the password is in no file afterwards.
2. `courses`, `assignments`, `grades`, `announcements`, `calendar`, `forums`, `messages` and `files` answer with the same JSON keys the
   Canvas path gives: ended and hidden courses are left out, an extension moves a due date, a quiz is a pending
   task, a gradebook column typed in by hand is a grade, a hidden gradebook hides nothing else; `messages` carries
   what a course contact wrote (never a classmate's, nor a message older than the term) and the site's notifications.
3. `archivos bajar` + `buscar` + `archivos leer` work on a downloaded file. A file on another host is refused, and
   one the Moodle redirects to another host is fetched there without the token.
4. `mcp` answers the handshake and runs tools over stdio.
5. Moodle only ever saw read functions, with the token in the request body, and `logout` forgets the token
   here without revoking it there (it is the one the student's Moodle app uses).

`test_moodle_through_the_browser`, at a Moodle under a folder whose users log in with the university's account:
`login` takes the link its app launch page shows a logged-in browser; the time zone falls back to the computer's;
a token Moodle stops accepting is reported with what to do, and a new `login` revives the account. A Moodle with
its mobile services off is refused with the reason.

`test_moodle_browser_login` (skipped without Chrome, Chromium, Brave or Edge, which it runs headless): `login
--browser` opens the browser on the launch page, the university's sign-on signs the student in inside it, and the
token the page hands over (as a link, or as a redirect under the university's own scheme) is saved; the password
only ever went from the browser to the sign-on. The temporary profile is gone afterwards. A Moodle that won't let
the app in through the browser is refused at once with the reason (the browser starting even where TMPDIR is too
long for its socket), and so are a browser that isn't there and `--browser` beside `--username`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
from datetime import timedelta, timezone
from pathlib import Path

import pytest
from fake_moodle import LOGIN_BROWSER, PASSWORD, TOKEN, USER, FakeMoodle
from test_e2e import CLI, T0, Student, at

from kampus import browser_login
from kampus import moodle as kampus_moodle

BROWSER = next(filter(None, map(shutil.which, browser_login.CANDIDATES)), None)

READS = {"core_webservice_get_site_info", "core_user_get_users_by_field", "core_enrol_get_users_courses",
         "core_course_get_courses_by_field", "core_course_get_contents", "core_calendar_get_calendar_events",
         "gradereport_user_get_grade_items", "mod_assign_get_assignments", "mod_assign_get_submission_status",
         "mod_quiz_get_quizzes_by_courses", "mod_quiz_get_user_attempts", "mod_forum_get_forums_by_courses",
         "mod_forum_get_forum_discussions", "mod_forum_get_discussion_posts", "core_message_get_conversations",
         "core_message_get_conversation_messages", "message_popup_get_popup_notifications"}


def due(days: int) -> str:
    return (T0 + timedelta(days=days)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def student(tmp: Path, moodle: FakeMoodle) -> Student:
    tmp.mkdir(exist_ok=True)
    return Student(tmp, moodle)


def test_moodle_student_path(tmp_path):
    with FakeMoodle() as moodle:
        s = student(tmp_path / "a", moodle)
        assert "kampus login" in s.run("assignments", ok=False).stderr

        wrong = s.run("login", "--url", moodle.base, "--username", USER, "--stdin", stdin="otra-clave\n", ok=False)
        assert "username and password" in wrong.stderr and not (s.home / "token.env").exists()

        done = s.json("login", "--url", moodle.base + "/login/index.php", "--username", USER, "--stdin",
                      stdin=PASSWORD + "\n")
        assert done["lms"] == "moodle" and done["university"] == "Universidad Moodle de Ejemplo", done
        assert done["url"] == moodle.base and done["timezone"] == "America/Lima" and done["courses"] == 2, done
        assert (s.home / "token.env").read_text(encoding="utf-8").strip() == f"MOODLE_TOKEN={TOKEN}"
        assert oct((s.home / "token.env").stat().st_mode & 0o777) == "0o600"
        kept = [p for p in (tmp_path / "a").rglob("*") if p.is_file() and PASSWORD.encode() in p.read_bytes()]
        assert not kept, f"the password was only for the exchange: {kept}"
        status = s.json("status")
        assert status["lms"] == "moodle" and status["url"] == moodle.base and status["token_saved"], status
        assert not status["renews"] and not status["chain_cut"]
        assert "Moodle" in s.run("status").stdout

        courses = {c["name"]: c for c in s.json("courses")}
        assert set(courses) == {"Cálculo de una variable", "Física I: Mecánica & Ondas"}, "ended and hidden stay out"
        assert courses["Cálculo de una variable"]["current_score"] == 78.5
        assert courses["Física I: Mecánica & Ondas"]["current_score"] is None, "its gradebook is hidden"

        pending = {t["assignment"]: t for t in s.json("assignments")}
        assert set(pending) == {"Taller 2: Derivadas", "Lección 1: Cinemática"}, "handed in or graded is not pending"
        workshop = pending["Taller 2: Derivadas"]
        assert {"course", "assignment", "due", "late", "points", "url"} <= set(workshop)
        assert workshop["due"] == due(4), "the extension the student was given, not the course's date"
        assert workshop["url"] == f"{moodle.base}/mod/assign/view.php?id=301" and workshop["points"] == 10
        assert pending["Lección 1: Cinemática"]["quiz"]["time_limit"] == 30

        grades = s.json("grades", "--course", "calculo")
        assert {"course", "current_score", "assignments"} <= set(grades[0])
        graded = {g["assignment"]: g for g in grades[0]["assignments"]}
        assert set(graded) == {"Deber 1: Límites", "Control de lectura 1", "Examen parcial", "Participación"}
        assert graded["Deber 1: Límites"]["score"] == 8.5
        assert "ejercicio 4" in graded["Deber 1: Límites"]["feedback"]["comments"][0]["text"]
        assert graded["Examen parcial"]["points"] == 20 and graded["Participación"]["grade"] == "Satisfactorio"

        news = {a["title"]: a for a in s.json("announcements")}
        assert set(news) == {"Bienvenida al curso", "Cambio de aula"}
        welcome = news["Bienvenida al curso"]
        assert [f["file"] for f in welcome["files"]] == ["silabo-matg1049.pdf"] and welcome["author"] == "Docente Uno"
        assert welcome["links"] and "docs.google.com" in welcome["links"][0]["url"]

        events = s.json("calendar")["events"]
        assert [e["title"] for e in events] == ["Examen parcial de Cálculo"], "a deadline is a task, not an event"
        assert events[0]["location"] == "Aula 204" and events[0]["start"] == due(5)
        forum = s.json("forums")
        assert len(forum) == 1 and forum[0]["participated"] and forum[0]["replies_to_you"] == 1, forum
        inbox = s.json("messages")
        assert [(m["kind"], m["author"]) for m in inbox] == [("notification", None), ("message", "Docente Uno")], inbox
        assert "ejercicio 4" in inbox[1]["text"] and inbox[1]["course"] == "Cálculo de una variable"
        assert inbox[0]["course"] == "Cálculo de una variable" and inbox[0]["url"].endswith("/mod/assign/view.php?id=302")
        assert s.json("people", "--course", "calculo")[0]["staff"] == [
            {"name": "Docente Uno", "role": "teacher", "email": None}]

        files = {f["file"]: f for f in s.json("files", "--course", "calculo")}
        assert set(files) == {"Capítulo 3: Derivadas", "silabo-matg1049.pdf", "taller-2-especificacion.pdf",
                              "guía de estudio"}, "nothing from the section this student cannot see"
        chapter = files["Capítulo 3: Derivadas"]
        assert chapter["extension"] == "pdf" and chapter["module"] == "Unidad 1: Derivadas"
        assert chapter["url"] == f"{moodle.base}/mod/resource/view.php?id=201"
        by_folder = {f["folder"] for f in s.json("files", "--name", "material de apoyo")}
        assert by_folder == {"Material de apoyo", "Material de apoyo/guias"}

        downloaded = s.json("files", "download", str(chapter["id"]))
        assert Path(downloaded[0]["local_path"]).read_bytes()[:5] == b"%PDF-"
        hits = s.json("search", "derivadas")
        assert hits and hits[0]["file"] == "Capítulo 3: Derivadas" and hits[0]["page"] and hits[0]["text"]
        assert s.json("files", "read", str(chapter["id"]), "--pages", "1-1")["content"]
        guide = s.json("files", "download", str(files["guía de estudio"]["id"]))
        assert Path(downloaded[0]["local_path"]).exists() and guide[0]["local_path"], "a file a text links to"

        physics = {f["file"]: f["id"] for f in s.json("files", "--course", "fisica")}
        foreign = s.json("files", "download", str(physics["Lectura en otro servidor"]), ok=False)
        assert foreign[0]["local_path"] is None and "Not the LMS's address" in foreign[0]["error"]
        stored = s.json("files", "download", str(physics["Lectura en el repositorio"]))
        assert Path(stored[0]["local_path"]).read_bytes()[:5] == b"%PDF-"
        assert not moodle.leaks, f"the token left the university's host: {moodle.leaks}"

        mcp = subprocess.Popen([CLI, "mcp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                               text=True, env={**s.env, "KAMPUS_NOW": at(1)})
        requests = [{"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                     "params": {"name": "pending_assignments", "arguments": {"course": "calculo"}}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                     "params": {"name": "get_assignment", "arguments": {"assignment_id": 301}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call",
                     "params": {"name": "search_material", "arguments": {"query": "derivadas"}}}]
        out, _ = mcp.communicate("\n".join(json.dumps(r) for r in requests) + "\n", timeout=120)
        replies = {r["id"]: r for r in map(json.loads, out.splitlines())}
        instructions = replies[1]["result"]["instructions"]
        assert "Universidad Moodle de Ejemplo" in instructions and "Moodle" in instructions
        assert all(not replies[i]["result"]["isError"] for i in (2, 3, 4)), replies
        assert [t["assignment"] for t in json.loads(replies[2]["result"]["content"][0]["text"])] == [
            "Taller 2: Derivadas"]
        handed_out = json.loads(replies[3]["result"]["content"][0]["text"])
        assert [f["file"] for f in handed_out["files"]] == ["taller-2-especificacion.pdf"]
        assert handed_out["links"] and "especificación adjunta" in handed_out["instructions"]
        assert json.loads(replies[4]["result"]["content"][0]["text"])

        assert set(moodle.calls) <= READS, f"only reads may be asked for: {set(moodle.calls) - READS}"
        assert not moodle.tokens_in_urls, f"the token travels in the body, never in an address: {moodle.tokens_in_urls}"
        assert s.json("logout") == {"revoked": 0}
        assert not (s.home / "token.env").exists() and TOKEN in moodle.tokens, "the app's token is left alone"
        assert "kampus login" in s.json("assignments", "--refresh", ok=False)["error"]


def test_moodle_through_the_browser(tmp_path):
    with FakeMoodle(folder="/campus", login=LOGIN_BROWSER, profile_timezone="99") as moodle:
        s = student(tmp_path / "a", moodle)
        s.env["TZ"] = "America/Bogota"
        link = moodle.launch_link(kampus_moodle.launch_url(moodle.base, moodle.public_config(), "pasaporte-e2e"))
        assert link.startswith("moodlemobile://token=")

        done = s.json("login", "--url", moodle.base + "/my/", "--stdin", stdin=link + "\n")
        assert done["lms"] == "moodle" and done["url"] == moodle.base and done["courses"] == 2, done
        assert done["timezone"] == "America/Bogota", "the profile says «the site's zone»: the computer's stands in"
        assert (s.home / "token.env").read_text(encoding="utf-8").strip() == f"MOODLE_TOKEN={TOKEN}"
        assert s.json("assignments") and s.json("grades")
        chapter = next(f for f in s.json("files") if f["file"] == "Capítulo 3: Derivadas")
        assert s.json("files", "download", str(chapter["id"]))[0]["local_path"]

        moodle.tokens.clear()  # the university's token lifetime ran out
        assert "kampus login" in s.json("assignments", "--refresh", minutes=30, ok=False)["error"]
        assert s.json("status", minutes=30)["chain_cut"]
        stale = s.run("assignments", minutes=30)
        assert "kampus login" in stale.stderr and "Taller 2" in stale.stdout, "the saved copy answers meanwhile"

        moodle.tokens.add(TOKEN)
        s.json("login", "--stdin", minutes=31, stdin=TOKEN + "\n")  # a token as it is works too
        assert not s.json("status", minutes=31)["chain_cut"] and s.json("assignments", "--refresh", minutes=31)
        assert set(moodle.calls) <= READS and not moodle.tokens_in_urls and not moodle.leaks

    with FakeMoodle(mobile=False) as off:
        s = student(tmp_path / "b", off)
        refused = s.run("login", "--url", off.base, "--username", USER, "--stdin", stdin=PASSWORD + "\n", ok=False)
        assert "Moodle app services" in refused.stderr and not (s.home / "token.env").exists()


@pytest.mark.skipif(BROWSER is None, reason="no Chrome, Chromium, Brave or Edge to drive")
def test_moodle_browser_login(tmp_path):
    for launch in ("page", "redirect"):
        with FakeMoodle(folder="/campus", login=LOGIN_BROWSER, launch=launch) as moodle:
            s = student(tmp_path / launch, moodle)
            scratch = Path(tempfile.mkdtemp(dir="/tmp"))  # short: the browser keeps a Unix socket in its profile
            s.env.update(KAMPUS_BROWSER=BROWSER, KAMPUS_BROWSER_ARGS="--headless=new", TMPDIR=str(scratch))
            done = s.run("login", "--url", moodle.base, "--browser", "--json")
            saved = json.loads(done.stdout)
            assert saved["lms"] == "moodle" and saved["courses"] == 2, saved
            assert "window opened" in done.stderr and "never sees your password" in done.stderr
            assert (s.home / "token.env").read_text(encoding="utf-8").strip() == f"MOODLE_TOKEN={TOKEN}"
            assert moodle.browser_signins == 1, "the student signed in inside the browser"
            assert not list(scratch.iterdir()), "the temporary browser profile is deleted"
            scratch.rmdir()
            assert s.json("assignments"), launch
            assert set(moodle.calls) <= READS and not moodle.tokens_in_urls and not moodle.leaks

    with FakeMoodle() as form:  # signs in with its own form: no token for a browser
        s = student(tmp_path / "form", form)
        long_tmp = tmp_path / ("a-temporary-folder-whose-path-is-longer-than-a-unix-socket-can-take-" * 2)
        long_tmp.mkdir()
        s.env.update(KAMPUS_BROWSER=BROWSER, KAMPUS_BROWSER_ARGS="--headless=new", TMPDIR=str(long_tmp))
        refused = s.run("login", "--url", form.base, "--browser", ok=False)
        assert "answered without a token (HTTP 404)" in refused.stderr and "--username" in refused.stderr
        assert not (s.home / "token.env").exists()

        s.env["KAMPUS_BROWSER"] = os.path.join(str(tmp_path), "no-such-browser")
        assert "isn't there" in s.run("login", "--url", form.base, "--browser", ok=False).stderr
        both = s.run("login", "--url", form.base, "--browser", "--username", USER, ok=False)
        assert "leave out `--username`" in both.stderr

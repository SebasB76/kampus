"""The tools that work on what kampus already keeps, driven through the installed command against the fake Canvas
(fake_canvas.py), whose courses move from state1 to state2 the way a week of classes would.

`test_changes`: a first `changes` has nothing to say (the first read of a course is silent); after the courses
move on, it lists what moved: a due date pushed back, a grade, an announcement, a file, a new assignment. Asked
again it has nothing new, a window in days still finds them, and the MCP tool answers alike.

`test_standing`: from the course's weighted assignment groups, what is secured, what is left and the average it
takes to pass, with ungraded work never a zero and a group with no work yet wholly remaining; a target out of reach
says so. The grading breakdown is found in the downloaded course policies with its page, saved as the course's
scheme (a wrong one is refused with the reason), and used instead of the groups until it is cleared.
"""

from __future__ import annotations

import json
import subprocess

from fake_canvas import FakeCanvas
from test_e2e import CLI, MANUAL, Student, at


def mcp(s: Student, minutes: int, *calls: tuple[str, dict]) -> list[dict]:
    """Each tool call's result, through `kampus mcp` over stdio."""
    requests = [{"jsonrpc": "2.0", "id": 0, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}]
    requests += [{"jsonrpc": "2.0", "id": i, "method": "tools/call", "params": {"name": name, "arguments": args}}
                 for i, (name, args) in enumerate(calls, start=1)]
    done = subprocess.run([CLI, "mcp"], input="\n".join(json.dumps(r) for r in requests) + "\n", capture_output=True,
                          text=True, timeout=120, env={**s.env, "KAMPUS_NOW": at(minutes)})
    replies = {r["id"]: r for r in map(json.loads, done.stdout.splitlines())}
    return [replies[i]["result"] for i in range(1, len(calls) + 1)]


def test_changes(tmp_path):
    with FakeCanvas(MANUAL) as canvas:
        s = Student(tmp_path, canvas)
        s.run("login", "--url", canvas.base, "--stdin", stdin=MANUAL + "\n")
        first = s.json("changes")
        assert first["changes"] == [] and not first["since_last_look"], "a first read is silent"
        assert "Nothing new" in s.run("changes", minutes=1).stdout

        canvas.state = "state2"
        s.run("sync", minutes=60)
        seen = s.json("changes", "--peek", minutes=61)
        assert seen["since_last_look"]
        kinds = {(c["kind"], c["title"]) for c in seen["changes"]}
        assert {("due_changed", "Taller 3: Derivadas"), ("grade_posted", "Tarea 1: Vectores"),
                ("new_announcement", "Cambio de fecha del Taller 3"), ("new_file", "Sílabo MATG1049 2026-2T.pdf"),
                ("new_assignment", "Taller 2: Movimiento parabólico")} <= kinds, kinds
        moved = next(c for c in seen["changes"] if c["kind"] == "due_changed")
        assert moved["previous_due_at"] == "2026-09-30T04:59:59Z" and moved["due_at"] == "2026-10-01T04:59:59Z"
        text = s.run("changes", minutes=62).stdout
        assert "Due date moved: Taller 3: Derivadas" in text and "Tue Sep 29, 23:59 → Wed Sep 30, 23:59" in text, text
        assert "Grade posted: Tarea 1: Vectores — 9/10" in text

        assert s.json("changes", minutes=63)["changes"] == [], "shown once"
        physics = s.json("changes", "--days", "1", "--course", "fisica", minutes=64)["changes"]
        assert physics and {c["course_id"] for c in physics} == {102}
        tool, = mcp(s, 65, ("changes", {"days": 1}))
        assert not tool["isError"] and len(json.loads(tool["content"][0]["text"])["changes"]) == len(seen["changes"])


def test_standing(tmp_path):
    with FakeCanvas(MANUAL) as canvas:
        s = Student(tmp_path, canvas)
        s.run("login", "--url", canvas.base, "--stdin", stdin=MANUAL + "\n")
        calculus = s.json("standing", "--course", "paralelo5_")[0]
        assert calculus["basis"] == "canvas_weighted_groups" and calculus["verdict"] == "reachable", calculus
        assert (calculus["secured"], calculus["graded_share"], calculus["remaining"]) == (8.0, 10.0, 90.0)
        assert calculus["needed_on_remaining"] == 57.8 and calculus["current_percent"] == 80.0
        assert not calculus["warnings"] and calculus["passing_assumed"]
        exams = next(c for c in calculus["components"] if c["name"] == "Exámenes")
        assert exams["weight"] == 60 and exams["average"] is None and exams["items"] == []
        workshop = next(i for c in calculus["components"] for i in c["items"] if i["name"] == "Taller 3: Derivadas")
        assert workshop["status"] == "ungraded" and workshop["weight"] == 20.0, "20 of the group's 40 points"

        canvas.state = "state2"
        s.run("sync", minutes=60)
        physics = s.json("standing", "--course", "fisica", minutes=61)[0]
        assert (physics["secured"], physics["remaining"], physics["needed_on_remaining"]) == (27.0, 70.0, 47.1)
        high = s.json("standing", "--course", "fisica", "--target", "98", minutes=61)[0]
        assert high["verdict"] == "out_of_reach" and high["max_possible"] == 97.0
        assert "Even with 100 %" in s.run("standing", "--course", "fisica", "--target", "98", minutes=61).stdout

        s.json("files", "download", "5020", minutes=62)
        found = s.json("standing", "--course", "fisica", "--find-scheme", minutes=62)["pages"]
        assert found[0]["file"] == "Políticas del curso.pdf" and found[0]["page"] == 2
        assert [(p["name"], p["weight"]) for p in found[0]["proposal"]] == [
            ("primer parcial", 30), ("segundo parcial", 30), ("laboratorio", 20), ("deberes", 20)]

        wrong = {"components": [{"name": "Parciales", "weight": 70, "match": ["parcial"]},
                                {"name": "Deberes", "weight": 20, "match": ["tarea"]}], "sources": ["page 2"]}
        refused = s.json("standing", "--course", "fisica", "--scheme", "-", stdin=json.dumps(wrong), minutes=63, ok=False)
        assert "add up to 90" in refused["error"]
        scheme = {"components": [{"name": "Parciales", "weight": 60, "match": ["parcial"], "expected_count": 2},
                                 {"name": "Laboratorio", "weight": 20, "match": ["laboratorio"]},
                                 {"name": "Deberes", "weight": 20, "match": ["tarea", "taller", "deber"]}],
                  "sources": ["Políticas del curso.pdf, page 2"]}
        saved = s.json("standing", "--course", "fisica", "--scheme", "-", stdin=json.dumps(scheme), minutes=63)[0]
        assert saved["basis"] == "saved_scheme" and saved["sources"] == ["Políticas del curso.pdf, page 2"]
        assert (saved["secured"], saved["remaining"], saved["needed_on_remaining"]) == (9.0, 90.0, 56.7), saved
        partials = next(c for c in saved["components"] if c["name"] == "Parciales")
        assert partials["not_in_lms_yet"] == 1, "the second partial is not in the LMS yet"
        tool, = mcp(s, 64, ("standing", {"course": "fisica"}))
        assert json.loads(tool["content"][0]["text"])[0]["basis"] == "saved_scheme"
        assert s.json("standing", "--course", "fisica", "--clear-scheme", minutes=65)["cleared"]
        assert s.json("standing", "--course", "fisica", minutes=65)[0]["basis"] == "canvas_weighted_groups"

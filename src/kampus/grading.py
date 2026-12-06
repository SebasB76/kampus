"""How the student stands in each course, and what they need on the rest: deterministic arithmetic, no guessing.

A course's grade is a set of weighted components, each a pool of graded work counted by points (the sum of the
scores over the sum of what they were out of, as Canvas averages an assignment group). Where the components come
from, in this order:

  saved_scheme            what the student saved for the course (`kampus standing --scheme`), usually read off
                          the syllabus: components with their weight and the words their assignments carry
  canvas_weighted_groups  the course weighs its assignment groups («Exams 40 %»), with their drop rules
  canvas_points / moodle_points
                          every graded item counts by its points (Canvas's default, Moodle's «natural» total)

Work not graded yet is never a zero: it is what is left to earn. Every figure is points of the final grade out of
100: `secured` is earned for good (what is graded, weighed by its share of the final grade), `remaining` is what
the work still ungraded is worth, and `needed_on_remaining` the average it takes there to reach the target (the
passing grade unless the student names one). A component with no work in the LMS yet counts as wholly remaining.

Drop rules (Canvas's «drop the lowest 2») apply to what is graded; the projection keeps everything still ungraded.
"""

from __future__ import annotations

import json
import re
import sqlite3
from dataclasses import dataclass, field

from kampus.catalog import fold

DEFAULT_PASSING = 60.0
TOLERANCE = 0.01
MAX_COMPONENTS = 20

SAVED, CANVAS_WEIGHTED, CANVAS_POINTS, MOODLE_POINTS = (
    "saved_scheme", "canvas_weighted_groups", "canvas_points", "moodle_points")


class SchemeError(ValueError):
    """A scheme that cannot be used, with everything wrong with it."""


@dataclass
class Item:
    id: int
    name: str
    points: float | None
    score: float | None
    excused: bool = False
    due: str | None = None
    url: str | None = None
    dropped: bool = False

    @property
    def graded(self) -> bool:
        return self.score is not None and not self.excused and (self.points or 0) > 0

    @property
    def open(self) -> bool:
        return self.score is None and not self.excused and (self.points or 0) > 0


@dataclass
class Component:
    name: str
    weight: float
    items: list[Item] = field(default_factory=list)
    drop_lowest: int = 0
    drop_highest: int = 0
    never_drop: frozenset[int] = frozenset()
    expected_count: int | None = None  # how many grades the syllabus says it will have, some maybe not in the LMS yet

    def drop(self) -> None:
        """Canvas's drop rules on what is graded: the lowest (or highest) percentages, never one it protects."""
        candidates = sorted((i for i in self.items if i.graded and i.id not in self.never_drop),
                            key=lambda i: i.score / i.points)
        graded = sum(1 for i in self.items if i.graded)
        low = min(self.drop_lowest, max(0, graded - 1))
        for i in candidates[:low]:
            i.dropped = True
        rest = [i for i in candidates if not i.dropped]
        high = min(self.drop_highest, max(0, graded - low - 1))
        for i in rest[len(rest) - high:] if high else []:
            i.dropped = True

    def totals(self) -> tuple[float, float, float, int]:
        """(score earned, points graded, points still open, grades the LMS does not have yet)."""
        kept = [i for i in self.items if i.graded and not i.dropped]
        opened = [i for i in self.items if i.open]
        earned, graded, left = sum(i.score for i in kept), sum(i.points for i in kept), sum(i.points for i in opened)
        known = len(kept) + len(opened) + sum(1 for i in self.items if i.dropped)
        missing = max(0, (self.expected_count or 0) - known)
        if missing:  # not created in the LMS yet: as many points as the mean known one (1 each when none is known)
            mean = (graded + left) / (len(kept) + len(opened)) if kept or opened else 1.0
            left += missing * mean
        return earned, graded, left, missing


# -- schemes the student saves ----------------------------------------------------------------------


def validate(raw) -> dict:
    """A saved scheme in its stored form, or SchemeError listing everything wrong with it.

    {"components": [{"name": "Exams", "weight": 40, "match": ["examen", "parcial"], "assignment_ids": [12],
                     "expected_count": 2}, ...],
     "passing_grade": 60, "sources": ["Políticas del curso.pdf, page 2"]}"""
    errors: list[str] = []
    if not isinstance(raw, dict):
        raise SchemeError("A scheme is an object with \"components\".")
    comps = raw.get("components")
    if not isinstance(comps, list) or not comps:
        errors.append("\"components\" must list at least one part of the grade, each with \"name\" and \"weight\".")
        comps = []
    if len(comps) > MAX_COMPONENTS:
        errors.append(f"At most {MAX_COMPONENTS} components.")
    found = []
    for n, c in enumerate(comps[:MAX_COMPONENTS], start=1):
        if not isinstance(c, dict):
            errors.append(f"Component {n} must be an object.")
            continue
        name = " ".join(str(c.get("name") or "").split())
        label = f"\"{name}\"" if name else f"component {n}"
        if not name:
            errors.append(f"Component {n} has no \"name\".")
        try:
            weight = float(c.get("weight"))
        except (TypeError, ValueError):
            errors.append(f"The weight of {label} must be a number (its percent of the final grade).")
            weight = 0.0
        if not 0 < weight <= 100:
            errors.append(f"The weight of {label} must be more than 0 and at most 100.")
        match = c.get("match") or []
        match = [match] if isinstance(match, str) else match
        ids = c.get("assignment_ids") or []
        if not isinstance(match, list) or not all(isinstance(m, str) and m.strip() for m in match):
            errors.append(f"\"match\" of {label} must be a list of words its assignments carry.")
            match = []
        if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            errors.append(f"\"assignment_ids\" of {label} must be a list of assignment ids.")
            ids = []
        if not match and not ids:
            errors.append(f"{label} needs \"match\" words or \"assignment_ids\" to know which grades are its own.")
        expected = c.get("expected_count")
        if expected is not None and (not isinstance(expected, int) or isinstance(expected, bool) or not 1 <= expected <= 200):
            errors.append(f"\"expected_count\" of {label} must be how many grades it will have (1 to 200).")
            expected = None
        found.append({"name": name, "weight": weight, "match": [" ".join(m.split()) for m in match],
                      "assignment_ids": ids, "expected_count": expected})
    total = sum(c["weight"] for c in found)
    if found and abs(total - 100) > 0.5:
        errors.append(f"The weights add up to {total:g} %, not 100 %.")
    if len({fold(c["name"]) for c in found}) != len(found):
        errors.append("Two components share a name.")
    passing = raw.get("passing_grade")
    if passing is not None:
        try:
            passing = float(passing)
            if not 0 < passing <= 100:
                raise ValueError
        except (TypeError, ValueError):
            errors.append("\"passing_grade\" must be a number out of 100.")
            passing = None
    sources = raw.get("sources") or []
    sources = [sources] if isinstance(sources, str) else sources
    if not isinstance(sources, list) or not all(isinstance(x, str) for x in sources) or not any(x.strip() for x in sources):
        errors.append("\"sources\" must say where the weights come from (a file and its page, an announcement, or "
                      "\"the professor said so in class\").")
        sources = []
    if errors:
        raise SchemeError(" ".join(errors))
    return {"components": found, "passing_grade": passing, "sources": [x.strip() for x in sources if x.strip()]}


def saved_scheme(conn: sqlite3.Connection, course_id: int) -> dict | None:
    row = conn.execute("SELECT scheme, saved_at FROM grading_schemes WHERE course_id = ?", (course_id,)).fetchone()
    return {**json.loads(row["scheme"]), "saved_at": row["saved_at"]} if row else None


def save_scheme(conn: sqlite3.Connection, course_id: int, raw, now: str) -> dict:
    scheme = validate(raw)
    conn.execute("INSERT INTO grading_schemes(course_id, scheme, saved_at) VALUES (?, ?, ?) ON CONFLICT(course_id) "
                 "DO UPDATE SET scheme = excluded.scheme, saved_at = excluded.saved_at",
                 (course_id, json.dumps(scheme, ensure_ascii=False), now))
    conn.commit()
    return scheme


def clear_scheme(conn: sqlite3.Connection, course_id: int) -> bool:
    cur = conn.execute("DELETE FROM grading_schemes WHERE course_id = ?", (course_id,))
    conn.commit()
    return cur.rowcount == 1


# -- the components of one course ---------------------------------------------------------------------


def _items(conn: sqlite3.Connection, course_id: int) -> list[tuple[Item, int | None]]:
    rows = conn.execute(
        """SELECT id, name, points_possible, score, excused, due_at, html_url, group_id FROM assignments
           WHERE course_id = ? AND active = 1 AND COALESCE(counts, 1) = 1 ORDER BY due_at IS NULL, due_at, id""",
        (course_id,)).fetchall()
    return [(Item(r["id"], r["name"], r["points_possible"], r["score"], bool(r["excused"]), r["due_at"],
                  r["html_url"]), r["group_id"]) for r in rows]


def _from_scheme(scheme: dict, items: list[Item]) -> tuple[list[Component], list[Item]]:
    """Each assignment feeds one component: the one naming its id, else the first whose words its name carries."""
    comps = [Component(c["name"], c["weight"], expected_count=c.get("expected_count")) for c in scheme["components"]]
    by_id = {aid: comp for comp, c in zip(comps, scheme["components"]) for aid in c["assignment_ids"]}
    loose = []
    for item in items:
        comp = by_id.get(item.id) or next(
            (comp for comp, c in zip(comps, scheme["components"])
             if any(_carries(item.name, m) for m in c["match"])), None)
        if comp is None:
            loose.append(item)
        else:
            comp.items.append(item)
    return comps, loose


def _carries(name: str, word: str) -> bool:
    return re.search(rf"\b{re.escape(fold(word))}", fold(name)) is not None


def _components(conn: sqlite3.Connection, course: sqlite3.Row, lms: str) -> tuple[str, list[Component], list[Item], dict | None]:
    pairs = _items(conn, course["id"])
    items = [i for i, _ in pairs]
    scheme = saved_scheme(conn, course["id"])
    if scheme is not None:
        comps, loose = _from_scheme(scheme, items)
        return SAVED, comps, loose, scheme
    if lms == "canvas" and course["weighted_groups"]:
        groups = conn.execute("SELECT * FROM assignment_groups WHERE course_id = ? ORDER BY position, id",
                              (course["id"],)).fetchall()
        comps = {}
        for g in groups:
            rules = json.loads(g["rules"] or "{}")
            comps[g["id"]] = Component(g["name"] or "Assignments", float(g["weight"] or 0),
                                       drop_lowest=int(rules.get("drop_lowest") or 0),
                                       drop_highest=int(rules.get("drop_highest") or 0),
                                       never_drop=frozenset(rules.get("never_drop") or []))
        loose = []
        for item, group in pairs:
            (comps[group].items if group in comps else loose).append(item)
        if any(c.weight > 0 for c in comps.values()):
            return CANVAS_WEIGHTED, [c for c in comps.values() if c.weight > 0], loose, None
    return (MOODLE_POINTS if lms == "moodle" else CANVAS_POINTS), [Component("All graded work", 100.0, items)], [], None


# -- the arithmetic -------------------------------------------------------------------------------------


def _round(value: float | None, digits: int = 1) -> float | None:
    return None if value is None else round(value + 0.0, digits) + 0.0


def compute(components: list[Component], target: float) -> dict:
    """The standing under these components, every figure out of 100 of the final grade."""
    total_weight = sum(c.weight for c in components) or 100.0
    secured = remaining = graded_share = 0.0
    current_num = current_den = 0.0
    parts = []
    for c in components:
        c.drop()
        earned, graded, left, missing = c.totals()
        known = graded + left
        share = c.weight / total_weight * 100
        if known > 0:
            secured += share * earned / known
            remaining += share * left / known
            graded_share += share * graded / known
        else:
            remaining += share  # nothing of it in the LMS yet: all of it is still to earn
        if graded > 0:
            current_num += c.weight * earned / graded
            current_den += c.weight
        parts.append({
            "name": c.name, "weight": _round(share, 2),
            "average": _round(earned / graded * 100) if graded else None,
            "graded_share": _round(graded / known * 100) if known else 0.0,
            **({"drop_lowest": c.drop_lowest} if c.drop_lowest else {}),
            **({"drop_highest": c.drop_highest} if c.drop_highest else {}),
            **({"not_in_lms_yet": missing} if missing else {}),
            "items": [{"id": i.id, "name": i.name, "points": i.points, "score": i.score,
                       "status": "excused" if i.excused else "dropped" if i.dropped else "graded" if i.graded
                       else "ungraded" if i.open else "no points",
                       "weight": _round(share * i.points / known, 2) if known and i.points and not i.excused else None,
                       "due": i.due, "url": i.url}
                      for i in c.items],
        })
    possible = secured + remaining
    if graded_share < TOLERANCE:
        verdict = "no_grades" if remaining > TOLERANCE else "nothing_to_grade"
    elif secured >= target - TOLERANCE:
        verdict = "reached"
    elif possible < target - TOLERANCE:
        verdict = "out_of_reach"
    else:
        verdict = "reachable"
    needed = (target - secured) / remaining * 100 if remaining > TOLERANCE and verdict in ("reachable", "no_grades") else None
    return {"verdict": verdict, "target": target,
            "current_percent": _round(current_num / current_den * 100) if current_den else None,
            "secured": _round(secured), "graded_share": _round(graded_share), "remaining": _round(remaining),
            "max_possible": _round(possible), "needed_on_remaining": _round(needed),
            "components": parts}


def weights(conn: sqlite3.Connection, course_id: int, lms: str) -> dict[int, float]:
    """How many points of the final 100 each assignment of a course is worth, where that can be worked out."""
    course = conn.execute("SELECT * FROM courses WHERE id = ?", (course_id,)).fetchone()
    if course is None:
        return {}
    _, comps, _, _ = _components(conn, course, lms)
    result = compute(comps, DEFAULT_PASSING)
    return {i["id"]: i["weight"] for c in result["components"] for i in c["items"] if i["weight"] is not None}


def _lms_percent(course: sqlite3.Row, lms: str) -> float | None:
    """The course's current score as the LMS shows it, as a percent: Canvas gives one; Moodle a total over its
    maximum («87/110»)."""
    if lms == "canvas":
        return course["current_score"]
    match = re.fullmatch(r"\s*([\d.]+)\s*/\s*([\d.]+)\s*", course["current_grade"] or "")
    return float(match[1]) / float(match[2]) * 100 if match and float(match[2]) else None


def standing(conn: sqlite3.Connection, ids: list[int] | None, lms: str, *, passing: float | None,
             target: float | None = None) -> list[dict]:
    """Each active course's standing: what is secured, what is left, and what it takes to pass (or reach `target`)."""
    marks = f" AND id IN ({','.join('?' * len(ids))})" if ids is not None else ""
    courses = conn.execute(f"SELECT * FROM courses WHERE active = 1{marks} ORDER BY name", ids or []).fetchall()
    out = []
    for course in courses:
        basis, comps, loose, scheme = _components(conn, course, lms)
        pass_mark = (scheme or {}).get("passing_grade") or passing
        result = compute(comps, target if target is not None else (pass_mark or DEFAULT_PASSING))
        warnings = []
        lms_percent = _lms_percent(course, lms)
        if (basis != SAVED and lms_percent is not None and result["current_percent"] is not None
                and abs(lms_percent - result["current_percent"]) > 1):
            warnings.append(f"The LMS shows {lms_percent:.1f} % and these figures give {result['current_percent']:.1f} %: "
                            "the course weighs its grades in a way the LMS doesn't tell (its syllabus does). Save "
                            "its scheme with `kampus standing --course … --scheme`.")
        if basis == CANVAS_POINTS and course["weighted_groups"]:
            warnings.append("The course weighs its assignment groups, but kampus couldn't read their weights yet: "
                            "every grade counts by its points until the next sync reads them.")
        elif basis in (CANVAS_POINTS, MOODLE_POINTS) and result["graded_share"]:
            warnings.append("Every grade counts by its points: the LMS shows no weights for this course. If the "
                            "syllabus weighs them («exams 40 %»), save that scheme.")
        out.append({"course": course["name"], "course_id": course["id"], "basis": basis,
                    "passing_grade": pass_mark or DEFAULT_PASSING, "passing_assumed": not pass_mark,
                    "lms_current_score": _round(lms_percent), **result,
                    "unassigned": [{"id": i.id, "name": i.name, "score": i.score, "points": i.points}
                                   for i in loose if i.graded or i.open],
                    "sources": (scheme or {}).get("sources") or [], "warnings": warnings})
    return out


# -- what the syllabus says ------------------------------------------------------------------------------

GRADING_WORDS = re.compile(r"\b(exam|examen|parcial|midterm|final|lecci|leccion|quiz|quices|control|tarea|deber|"
                           r"homework|assignment|taller|workshop|proyecto|project|laborator|lab|practica|participaci|"
                           r"exposici|presentaci|informe|report|evaluaci|ponderaci|weight|grading|calificaci|nota)",
                           re.IGNORECASE)
PERCENT = re.compile(r"(\d{1,3}(?:[.,]\d+)?)\s*%")
WEIGHTED_PART = re.compile(r"([^,;:%|\d]{2,60}?)\s*(\d{1,3}(?:[.,]\d+)?)\s*%")
GRADING_HEADER = re.compile(r"evaluaci|ponderaci|calificaci|grading|assessment|evaluation|weight", re.I)
POLICY_NAME = re.compile(r"s[iy]labo|syl+abus|pol[ií]tica|polic|evaluaci|r[uú]brica|contenido\s+de|programa", re.I)


def scheme_candidates(conn: sqlite3.Connection, ids: list[int] | None) -> dict:
    """Pages of the downloaded material that read like a grading breakdown (several «Exams … 35 %» lines), with a
    first reading of their lines, and the syllabus-like files not downloaded yet. A starting point the student
    confirms before saving: a page keeps its cite (file, page) so the scheme can name its source."""
    marks = f" AND c.course_id IN ({','.join('?' * len(ids))})" if ids is not None else ""
    rows = conn.execute(
        f"""SELECT c.text, c.page, f.id AS file_id, f.display_name, f.html_url, f.course_id, co.name AS course_name
            FROM chunks c JOIN files f ON f.id = c.file_id JOIN courses co ON co.id = f.course_id
            WHERE f.active = 1 AND co.active = 1 AND c.text LIKE '%\\%%' ESCAPE '\\'{marks}""", ids or []).fetchall()
    pages: dict[tuple[int, int], dict] = {}
    for r in rows:
        key = (r["file_id"], int(r["page"]))
        page = pages.setdefault(key, {"course": r["course_name"], "course_id": r["course_id"], "file_id": r["file_id"],
                                      "file": r["display_name"], "page": int(r["page"]), "url": r["html_url"],
                                      "lines": [], "proposal": []})
        for line in r["text"].splitlines():
            line = " ".join(line.split())
            if not (PERCENT.search(line) and GRADING_WORDS.search(line)) or len(line) > 300:
                continue
            page["lines"].append(line)
            # «primer parcial 30 %, segundo parcial 30 %, laboratorio 20 %» or a table row «Examen 20% 20% 35%»:
            # each name with the first percent after it
            for name, weight in WEIGHTED_PART.findall(line.split(":", 1)[-1] if ":" in line[:40] else line):
                name = name.strip(" .-–|*()")
                value = float(weight.replace(",", "."))
                if re.search(r"[^\W\d_]", name) and len(name) <= 40 and name[:1].isalnum() and 0 < value <= 100:
                    page["proposal"].append({"name": name, "weight": value})
    for key, page in pages.items():
        page["text"] = any(GRADING_HEADER.search(line) for line in page["lines"]) or POLICY_NAME.search(page["file"] or "")
    found, shown = [], set()
    for page in sorted(pages.values(), key=lambda p: (not POLICY_NAME.search(p["file"] or ""), -len(p["proposal"]))):
        twin = (page["file"], page["page"], json.dumps(page["proposal"]))
        if len(page["proposal"]) >= 2 and page.pop("text") and twin not in shown:
            shown.add(twin)
            found.append(page)
    marks = f" AND f.course_id IN ({','.join('?' * len(ids))})" if ids is not None else ""
    waiting = conn.execute(
        f"""SELECT f.id, f.display_name, f.html_url, co.name AS course_name FROM files f JOIN courses co
            ON co.id = f.course_id WHERE f.active = 1 AND co.active = 1 AND f.local_path IS NULL{marks}""",
        ids or []).fetchall()
    return {"pages": found[:8],
            "not_downloaded": [{"file_id": r["id"], "file": r["display_name"], "course": r["course_name"],
                                "url": r["html_url"]} for r in waiting if POLICY_NAME.search(r["display_name"] or "")]}

"""A course's material by week: what `kampus week` shows, and what a study guide or a cheat sheet is built from.

Instructors name their weeks in the module, the section or the folder («Semana 3: Derivadas», «SEMANA 1 / UNIDAD 1»,
«Semana-7 Sincrónico», «Week 2: Communication»): when a course does, a week is the material under that name
(`basis: "names"`). When it doesn't, week N is the N-th seven days from the term's start (the course's start on
Moodle), and a file belongs to the week it was added in (`basis: "dates"`). Either way, the assignments due within
the week's dates are listed beside the material, when the term's start is known.

`exam_weeks()` answers «what does the next exam cover?» from the calendar: from the week after the previous exam (or
the first week) to the exam's own week. An announcement that says otherwise wins, and the agent is told to look.
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from kampus import planner, queries, timefmt
from kampus.catalog import fold

WEEK = re.compile(r"\b(?:semana|week|sem|wk)s?\s*[-_.:#nº°]*\s*(\d{1,2})(?:\s*(?:-|–|a|al|y|to|and)\s*(\d{1,2}))?(?!\d)")
EXAM_KINDS = ("exam", "in_person")
EXAM_LOOKAHEAD = 90  # days ahead to look for the next exam


class WeekError(Exception):
    pass


def labels(*texts: str | None) -> set[int]:
    """The week numbers a module, section, folder or title names: «Semana 1-2» is both."""
    for text in texts:
        found = WEEK.search(fold(text or ""))
        if found:
            first, last = int(found[1]), int(found[2] or found[1])
            if 0 < first <= last <= first + 3:
                return set(range(first, last + 1))
            return {first}
    return set()


def _start(term_start: str | None, tz: ZoneInfo) -> date | None:
    moment = timefmt.parse(term_start)
    if moment is None:
        return None
    day = moment.astimezone(tz).date()
    return day - timedelta(days=day.weekday())  # weeks run Monday to Sunday


def week_of(term_start: str | None, moment: datetime | str, tz: ZoneInfo) -> int | None:
    start = _start(term_start, tz)
    when = timefmt.parse(moment) if isinstance(moment, str) else moment
    if start is None or when is None:
        return None
    return max(1, (when.astimezone(tz).date() - start).days // 7 + 1)


def _dates(start: date | None, n: int) -> tuple[date, date] | None:
    return (start + timedelta(weeks=n - 1), start + timedelta(weeks=n, days=-1)) if start else None


def _material(conn: sqlite3.Connection, cid: int) -> tuple[list[dict], list[dict]]:
    # a copy of another file, or last term's version of it, isn't this week's material
    files = {f["id"]: f for f in queries.files(conn, [cid]) if not f["copy_of"] and not f["previous_term"]}
    items = [i for i in queries.module_items(conn, [cid]) if i["kind"] not in ("heading", "label")]  # text, not material
    return list(files.values()), items


def _file(f: dict) -> dict:
    return {"file_id": f["id"], "file": f["file"], "extension": f.get("extension"), "pages": f.get("pages"),
            "downloaded": bool(f.get("downloaded")), "module": f.get("module"), "section": f.get("section"),
            "url": f.get("url")}


def _item(i: dict) -> dict:
    out = {"kind": i["kind"], "title": i["title"], "module": i["module"], "url": i["url"]}
    for key in ("file_id", "assignment_id", "link_id", "due"):
        if key in i:
            out[key] = i[key]
    return out


def course_weeks(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, course: dict,
                 first: int | None, last: int | None) -> dict:
    cid = course["id"]
    term_start = conn.execute("SELECT term_start FROM courses WHERE id = ?", (cid,)).fetchone()[0]
    start = _start(term_start, tz)
    current = week_of(term_start, now, tz)
    files, items = _material(conn, cid)
    file_weeks = {f["id"]: labels(f.get("module"), f.get("section"), f.get("folder"), f["file"]) for f in files}
    item_weeks = [labels(i["module"], i["section"], i["title"]) for i in items]
    named = any(file_weeks.values()) or any(item_weeks)
    if first is None:
        if current is None and not named:
            raise WeekError(f"{course['name']}: the LMS gives no term start and no week names; ask for `--week N`.")
        first = last = current if current is not None else max(set().union(*file_weeks.values(), *item_weeks))
    last = last or first
    weeks = []
    for n in range(first, last + 1):
        span = _dates(start, n)
        if named:
            week_files = [f for f in files if n in file_weeks[f["id"]]]
            week_items = [i for i, w in zip(items, item_weeks) if n in w and i["kind"] != "file"]
        else:
            week_files = [f for f in files if span and f.get("uploaded") and span[0] <= _local(f["uploaded"], tz) <= span[1]]
            week_items = []
        due = []
        if span:
            due = queries.assignments_between(conn, now, datetime.combine(span[0], datetime.min.time(), tz),
                                              datetime.combine(span[1] + timedelta(days=1), datetime.min.time(), tz),
                                              [cid])
        weeks.append({"week": n, "from": span[0].isoformat() if span else None,
                      "to": span[1].isoformat() if span else None,
                      "files": [_file(f) for f in week_files], "items": [_item(i) for i in week_items],
                      "due": [{"assignment_id": a["id"], "title": a["assignment"], "due": a["due"],
                               "submitted": a["submitted"], "url": a["url"]} for a in due]})
    return {"course": course["name"], "course_id": cid, "basis": "names" if named else "dates",
            "current_week": current, "weeks": weeks}


def _local(value: str, tz: ZoneInfo) -> date:
    return timefmt.parse(value).astimezone(tz).date()


def material(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, ids: list[int] | None,
             first: int | None = None, last: int | None = None) -> list[dict]:
    courses = [c for c in queries.courses(conn) if ids is None or c["id"] in ids]
    out = []
    for c in courses:
        try:
            out.append(course_weeks(conn, now, tz, c, first, last))
        except WeekError as exc:
            if ids is not None and len(ids) == 1:
                raise
            out.append({"course": c["name"], "course_id": c["id"], "basis": None, "current_week": None,
                        "weeks": [], "note": str(exc)})
    return out


def _is_exam(i: dict) -> bool:
    return i["kind"] in EXAM_KINDS or (i["kind"] in ("event", "quiz") and bool(planner.EXAM_WORDS.search(fold(i["title"]))))


def exam_weeks(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, cid: int, lms: str) -> dict:
    """The next exam of one course and the weeks it likely covers."""
    term_start = conn.execute("SELECT term_start FROM courses WHERE id = ?", (cid,)).fetchone()[0]
    upcoming = [i for i in planner.due_items(conn, now, [cid], EXAM_LOOKAHEAD, lms) if not i["late"] and _is_exam(i)]
    if not upcoming:
        raise WeekError(f"No exam in the next {EXAM_LOOKAHEAD} days on the LMS's calendar for this course; "
                        "give the weeks with `--weeks 1-6`.")
    nxt = upcoming[0]
    since = timefmt.parse(term_start) or (now - timedelta(days=180))
    past = [a for a in queries.assignments_between(conn, now, since, now, [cid])
            if a["delivery"] == queries.SCHEDULED_EVENT or planner.EXAM_WORDS.search(fold(a["assignment"]))]
    past += [{"assignment": e["title"], "due": e["start_at"]} for e in conn.execute(
        "SELECT title, start_at FROM calendar_events WHERE course_id = ? AND start_at >= ? AND start_at < ?",
        (cid, timefmt.iso(since), timefmt.iso(now))) if planner.EXAM_WORDS.search(fold(e["title"]))]
    previous = max(past, key=lambda a: a["due"], default=None)
    last = week_of(term_start, nxt["due"], tz)
    first = (week_of(term_start, previous["due"], tz) + 1) if previous and term_start else 1
    if last is None:
        raise WeekError("The LMS gives no term start for this course, so its weeks can't be dated: give them "
                        "with `--weeks 1-6`.")
    return {"exam": {"title": nxt["title"], "due": nxt["due"], "kind": nxt["kind"], "url": nxt["url"]},
            "previous_exam": {"title": previous["assignment"], "due": previous["due"]} if previous else None,
            "weeks": [min(first, last), last]}

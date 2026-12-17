"""The next weeks at a glance, and one line on how the student is doing: what `radar`, `brief` and the plan show.

The radar takes what is due in the window (assignments not handed in, quizzes, exams held in person, calendar
events, peer reviews), weighs each one where the course's grading says how much it is worth (grading.weights), and
points out:

  most_urgent   what to start on first, with a concrete first step: overdue work before anything else, then
                what is due soonest, a heavier item pulled ahead of a lighter one due a little earlier
  clashes       three or more things due within two days of each other
  unconfirmed   dates an announcement of the last weeks mentions («se entrega el miércoles 30») where the LMS has
                nothing due that day: worth checking with the instructor, never taken as a fact

The status says which of four states the student is in, with one action:

  stuck       passing a course is out of reach with what is left, or its absences are past the limit
  behind      work overdue and not handed in
  overloaded  four or more things due in the next three days, or a clash starting within them
  on_track    none of the above: the action is simply the next thing due
"""

from __future__ import annotations

import re
import sqlite3
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from kampus import attendance, grading, queries, timefmt
from kampus.catalog import fold

CLASH_WINDOW = timedelta(hours=48)
CLASH_SIZE = 3
SOON = timedelta(hours=72)
OVERLOAD = 4
ANNOUNCEMENTS_BACK = timedelta(days=21)
EXAM_WORDS = re.compile(r"\b(exam|examen|parcial|midterm|final|leccion|quiz|prueba|evaluacion)", re.I)

MONTHS = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8,
          "septiembre": 9, "setiembre": 9, "octubre": 10, "noviembre": 11, "diciembre": 12,
          "january": 1, "february": 2, "march": 3, "april": 4, "june": 6, "july": 7, "august": 8, "september": 9,
          "october": 10, "november": 11, "december": 12, "jan": 1, "feb": 2, "mar": 3, "apr": 4, "jun": 6,
          "jul": 7, "aug": 8, "sep": 9, "sept": 9, "oct": 10, "nov": 11, "dec": 12}
WEEKDAYS = {"lunes": 0, "martes": 1, "miercoles": 2, "jueves": 3, "viernes": 4, "sabado": 5, "domingo": 6,
            "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3, "friday": 4, "saturday": 5, "sunday": 6}
_MONTH = "|".join(sorted(MONTHS, key=len, reverse=True))
_DAY = "|".join(WEEKDAYS)
DATE_PATTERNS = [
    re.compile(rf"\b(?P<day>\d{{1,2}})\s+de\s+(?P<month>{_MONTH})\b(?:\s+(?:de|del)\s+(?P<year>\d{{4}}))?"),
    re.compile(rf"\b(?P<month>{_MONTH})\.?\s+(?P<day>\d{{1,2}})(?:st|nd|rd|th)?\b(?:,?\s+(?P<year>\d{{4}}))?"),
    re.compile(r"\b(?P<day>\d{1,2})/(?P<num>\d{1,2})(?:/(?P<year>\d{2,4}))?\b"),
    re.compile(rf"\b(?P<weekday>{_DAY})\s+(?P<day>\d{{1,2}})\b"),
]


# -- what is due --------------------------------------------------------------------------------


def _local_day(value: str | None, tz: ZoneInfo) -> date | None:
    moment = timefmt.parse(value)
    return moment.astimezone(tz).date() if moment else None


def due_items(conn: sqlite3.Connection, now: datetime, ids: list[int] | None, days: int, lms: str) -> list[dict]:
    """Everything due from a week ago (or earlier, while the LMS still takes it) to `days` ahead, soonest first, each with its weight in the
    final grade where it can be worked out: points of the final 100, with the work the LMS holds now (when a weighted
    group gets more work later, each item in it weighs less, so it is an upper bound)."""
    items = []
    weights: dict[int, dict[int, float]] = {}
    for t in queries.pending(conn, now, ids, days=days):
        if not t["due"]:
            continue
        if t["course_id"] not in weights:
            weights[t["course_id"]] = grading.weights(conn, t["course_id"], lms)
        kind = ("quiz" if t["quiz"] else "in_person" if t["delivery"] == queries.SCHEDULED_EVENT else "assignment")
        items.append({"kind": kind, "id": t["id"], "course": t["course"], "course_id": t["course_id"],
                      "title": t["assignment"], "due": t["due"], "late": t["late"], "points": t["points"],
                      "weight": weights[t["course_id"]].get(t["id"]), "delivery": t["delivery"], "url": t["url"]})
    marks = f" AND e.course_id IN ({','.join('?' * len(ids))})" if ids is not None else ""
    events = conn.execute(
        f"""SELECT e.*, c.name AS course_name FROM calendar_events e JOIN courses c ON c.id = e.course_id
            WHERE e.active = 1 AND c.active = 1 AND e.start_at >= ? AND e.start_at < ?{marks} ORDER BY e.start_at""",
        [timefmt.iso(now), timefmt.iso(now + timedelta(days=days)), *(ids or [])]).fetchall()
    for e in events:
        items.append({"kind": "exam" if EXAM_WORDS.search(fold(e["title"])) else "event", "id": e["id"],
                      "course": e["course_name"], "course_id": e["course_id"], "title": e["title"],
                      "due": e["start_at"], "late": False, "points": None, "weight": None, "delivery": None,
                      "location": e["location"], "url": e["html_url"]})
    marks = f" AND r.course_id IN ({','.join('?' * len(ids))})" if ids is not None else ""
    reviews = conn.execute(
        f"""SELECT r.*, c.name AS course_name FROM peer_reviews r JOIN courses c ON c.id = r.course_id
            WHERE r.done = 0 AND c.active = 1 AND r.due_at >= ? AND r.due_at < ?{marks}""",
        [timefmt.iso(now - timedelta(days=7)), timefmt.iso(now + timedelta(days=days)), *(ids or [])]).fetchall()
    for r in reviews:
        items.append({"kind": "peer_review", "id": r["id"], "course": r["course_name"], "course_id": r["course_id"],
                      "title": f"Review a classmate: {r['title']}", "due": r["due_at"],
                      "late": r["due_at"] < timefmt.iso(now), "points": None, "weight": None, "delivery": None,
                      "url": r["html_url"]})
    return sorted(items, key=lambda i: (i["due"], i["course"] or ""))


def _urgency(item: dict, now: datetime) -> tuple:
    """Overdue first (the most recent first: it is the likeliest still taken); then hours left, each point of the
    final grade an item is worth pulling it two hours ahead, a day at most."""
    hours = (timefmt.parse(item["due"]) - now).total_seconds() / 3600
    if item["late"]:
        return (0, -hours)
    return (1, hours - min(2 * (item["weight"] or 0), 24))


def first_step(conn: sqlite3.Connection, now: datetime, item: dict) -> str:
    """One concrete thing to do now for this item."""
    if item["kind"] in ("exam", "in_person"):
        return (f"List what it covers with `kampus week --course \"{item['course']}\" --exam`, check the "
                "announcements for what the instructor said it takes in, then review that material.")
    if item["kind"] == "event":
        return "Check the event's details in the LMS and put it in your calendar."
    if item["kind"] == "peer_review":
        return "Open the review in the LMS and read your classmate's work once before scoring it."
    details = queries.assignment(conn, now, item["id"])
    if item["kind"] == "quiz":
        quiz = details.get("quiz") or {}
        limit = f" It has a {quiz['time_limit']}-minute limit." if quiz.get("time_limit") else ""
        return f"Review the material first, then take it in one sitting before it closes.{limit}"
    if details["files"]:
        f = details["files"][0]
        return f"Open \"{f['file']}\" (`kampus files download {f['id']}`): the instructions are there."
    if details["links"]:
        return f"Open \"{details['links'][0]['title']}\" ({details['links'][0]['url']}): it's what the instructions point to."
    if details["instructions"]:
        return f"Read the instructions at {item['url']} and write down what to hand in."
    return f"Open it in the LMS to see what it asks: {item['url']}"


def clashes(items: list[dict]) -> list[dict]:
    """Stretches of two days holding CLASH_SIZE or more things due, none overlapping the next."""
    upcoming = [i for i in items if not i["late"]]
    found, start = [], 0
    while start < len(upcoming):
        first = timefmt.parse(upcoming[start]["due"])
        group = [i for i in upcoming[start:] if timefmt.parse(i["due"]) - first <= CLASH_WINDOW]
        if len(group) >= CLASH_SIZE:
            found.append({"from": group[0]["due"], "to": group[-1]["due"], "items": group})
            start += len(group)
        else:
            start += 1
    return found


# -- dates the announcements mention -------------------------------------------------------------------


def _resolve(match: re.Match, posted: date) -> date | None:
    """The date a mention means: the first one on or after the announcement's day."""
    parts = match.groupdict()
    day = int(parts["day"])
    if parts.get("weekday"):
        weekday = WEEKDAYS[fold(parts["weekday"])]
        for ahead in range(0, 62):
            candidate = posted + timedelta(days=ahead)
            if candidate.day == day and candidate.weekday() == weekday:
                return candidate
        return None
    month = MONTHS.get(fold(parts["month"] or "")) if parts.get("month") else int(parts["num"])
    year = int(parts["year"]) if parts.get("year") else posted.year
    year = year + 2000 if year < 100 else year
    try:
        found = date(year, month, day)
    except (TypeError, ValueError):
        return None
    if not parts.get("year") and found < posted - timedelta(days=1):
        try:
            found = date(year + 1, month, day)
        except ValueError:
            return None
    return found


def mentioned_dates(text: str, posted: date) -> list[tuple[date, str]]:
    """(date, the sentence that says it) for every date a text mentions."""
    folded = fold(text)
    out = []
    taken: list[tuple[int, int]] = []
    for pattern in DATE_PATTERNS:
        for m in pattern.finditer(folded):
            if any(a < m.end() and m.start() < b for a, b in taken):
                continue
            when = _resolve(m, posted)
            if when is None:
                continue
            taken.append(m.span())
            start = max(text.rfind(".", 0, m.start()), text.rfind("\n", 0, m.start())) + 1
            end = min(x for x in (text.find(".", m.end()), text.find("\n", m.end()), len(text)) if x != -1)
            out.append((when, " ".join(text[start:end].split())[:200]))
    return out


def unconfirmed(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, ids: list[int] | None, days: int,
                items: list[dict]) -> list[dict]:
    """Dates recent announcements mention, inside the window, on a day the course has nothing due in the LMS."""
    known = {(i["course_id"], _local_day(i["due"], tz)) for i in items}
    today, last = now.astimezone(tz).date(), (now + timedelta(days=days)).astimezone(tz).date()
    out, seen = [], set()
    for a in queries.announcements(conn, ids, limit=50):
        posted = timefmt.parse(a["posted"])
        if posted is None or now - posted > ANNOUNCEMENTS_BACK:
            continue
        for when, sentence in mentioned_dates(f"{a['title']}\n{a['text'] or ''}", posted.astimezone(tz).date()):
            key = (a["course_id"], when)
            if today <= when <= last and key not in known and key not in seen:
                seen.add(key)
                out.append({"date": when.isoformat(), "course": a["course"], "course_id": a["course_id"],
                            "says": sentence, "announcement": a["title"], "url": a["url"]})
    return sorted(out, key=lambda u: u["date"])


# -- the status line ------------------------------------------------------------------------------------


def status(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, items: list[dict], found_clashes: list[dict],
           lms: str, passing: float | None) -> dict:
    """{"state", "label", "reason", "action"}: how the student is doing, and the one thing to do about it."""
    risky = [r for r in grading.standing(conn, None, lms, passing=passing) if r["verdict"] == "out_of_reach"]
    over = [a for a in attendance.overview(conn, None) if a["status"] == "over"]
    if risky or over:
        if risky:
            r = risky[0]
            reason = f"in {r['course']}, even 100 % on what's left reaches {r['max_possible']:g} of {r['target']:g}"
        else:
            reason = f"in {over[0]['course']}, absences are past the limit"
        course = (risky or over)[0]["course"]
        return {"state": "stuck", "label": "stuck", "reason": reason,
                "action": f"Talk to the instructor of {course} this week: ask about make-up work or an improvement exam."}
    late = [i for i in items if i["late"]]
    if late:
        worst = max(late, key=lambda i: (i["weight"] or 0, i["due"]))
        return {"state": "behind", "label": "behind", "reason": f"{len(late)} overdue",
                "action": f"Hand in {worst['title']} ({worst['course']}) today; it was due "
                          f"{timefmt.until(worst['due'], now)}."}
    soon = [i for i in items if timefmt.parse(i["due"]) - now <= SOON]
    clash_soon = [c for c in found_clashes if timefmt.parse(c["from"]) - now <= SOON]
    if len(soon) >= OVERLOAD or clash_soon:
        pool = clash_soon[0]["items"] if clash_soon else soon
        first = min([i for i in soon if not i["late"]] + pool, key=lambda i: _urgency(i, now))
        return {"state": "overloaded", "label": "overloaded",
                "reason": f"{len(soon)} things due in the next 3 days" if len(soon) >= OVERLOAD
                else f"{len(pool)} things due within 2 days",
                "action": f"Finish {first['title']} ({first['course']}) today, then start the next one: spreading "
                          "them out is what keeps the last from being rushed."}
    nxt = next((i for i in items if not i["late"]), None)
    return {"state": "on_track", "label": "on track", "reason": "nothing overdue, nothing piling up",
            "action": (f"Next: {nxt['title']} ({nxt['course']}), {timefmt.human(nxt['due'], tz)}." if nxt
                       else "Nothing due in the window: a good week to get ahead on reading.")}


# -- the radar ----------------------------------------------------------------------------------------


def radar(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, lms: str, passing: float | None,
          ids: list[int] | None = None, days: int = 14) -> dict:
    items = due_items(conn, now, ids, days, lms)
    found = clashes(items)
    ranked = sorted(items, key=lambda i: _urgency(i, now))
    urgent = ranked[0] if ranked else None
    by_course: dict[int, dict] = {}
    for i in items:
        if not i["late"] and i["course_id"] not in by_course:
            by_course[i["course_id"]] = i
    return {"days": days, "status": status(conn, now, tz, items, found, lms, passing),
            "most_urgent": {**urgent, "first_step": first_step(conn, now, urgent)} if urgent else None,
            "next_by_course": sorted(by_course.values(), key=lambda i: i["due"]),
            "clashes": [{**c, "items": [i["title"] for i in c["items"]]} for c in found],
            "items": items, "unconfirmed_dates": unconfirmed(conn, now, tz, ids, days, items)}


"""The morning brief: today at a glance, short enough for a desktop notification.

It is the radar's status line and most urgent item, what is due today and tomorrow (and anything overdue), and
what changed in the courses since the last brief: grades, announcements, messages, due dates moved. The brief keeps
its own «last look» mark (changes.since_last_look with mark="brief"), so the brief that went out at 07:00 does not
use up what `kampus changes` shows, and a first brief looks back one day.

`notify()` hands the notification to the desktop: `notify-send` on Linux, `osascript` on macOS. The text goes as
arguments, never through a shell or into a script's source.
"""

from __future__ import annotations

import shutil
import sqlite3
import subprocess
import sys
from collections import Counter
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from kampus import changes, planner, timefmt

FIRST_LOOK = timedelta(days=1)
# The changes worth a line in the brief, in the order they are told; the rest are only counted.
NOTEWORTHY = ("grade_posted", "grade_changed", "due_changed", "new_assignment", "new_announcement", "new_message",
              "comment_posted", "discussion_reply", "event_changed", "new_event", "peer_review_assigned")
NOUN = {"grade_posted": ("grade", "grades"), "grade_changed": ("grade changed", "grades changed"),
        "due_changed": ("due date moved", "due dates moved"), "new_assignment": ("new assignment", "new assignments"),
        "new_announcement": ("announcement", "announcements"), "new_message": ("message", "messages"),
        "new_notification": ("notification", "notifications"), "comment_posted": ("comment", "comments"),
        "discussion_reply": ("forum reply", "forum replies"), "new_file": ("file", "files"),
        "file_updated": ("file updated", "files updated"), "new_link": ("link", "links"),
        "new_discussion": ("forum topic", "forum topics"), "new_event": ("calendar event", "calendar events"),
        "event_changed": ("event moved", "events moved"), "new_group": ("group", "groups"),
        "peer_review_assigned": ("peer review", "peer reviews"), "new_course": ("course", "courses")}


def _count(kinds: Counter) -> str:
    order = [k for k in NOUN if kinds[k]] + sorted(k for k in kinds if k not in NOUN)
    return ", ".join(f"{kinds[k]} {NOUN.get(k, (k.replace('_', ' '),) * 2)[kinds[k] != 1]}" for k in order)


def _clock(value: str, tz: ZoneInfo) -> str:
    return timefmt.parse(value).astimezone(tz).strftime("%H:%M")


def brief(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, lms: str, passing: float | None,
          ids: list[int] | None = None, *, peek: bool = False) -> dict:
    radar = planner.radar(conn, now, tz, lms, passing, ids, days=7)
    today = now.astimezone(tz).date()

    def day(item: dict):
        return timefmt.parse(item["due"]).astimezone(tz).date()

    news = changes.since_last_look(conn, now, ids, peek=peek, mark="brief", first_look=FIRST_LOOK)
    kinds = Counter(c["kind"] for c in news["changes"])
    data = {
        "date": today.isoformat(), "weekday": today.strftime("%A"),
        "status": radar["status"],
        "overdue": [i for i in radar["items"] if i["late"]],
        "today": [i for i in radar["items"] if not i["late"] and day(i) == today],
        "tomorrow": [i for i in radar["items"] if not i["late"] and day(i) == today + timedelta(days=1)],
        "most_urgent": radar["most_urgent"],
        "clashes": radar["clashes"],
        "unconfirmed_dates": radar["unconfirmed_dates"],
        "new": {"since": news["since"], "since_last_brief": news["since_last_look"], "counts": dict(kinds), "summary": _count(kinds),
                "highlights": [c for kind in NOTEWORTHY for c in news["changes"] if c["kind"] == kind]},
    }
    data["notification"] = notification(data, tz)
    return data


def notification(data: dict, tz: ZoneInfo) -> dict:
    """{"title", "body", "urgency"}: three or four short lines, the status's action first."""
    s = data["status"]
    lines = [s["action"]]
    if data["today"]:
        lines.append("Today: " + "; ".join(f"{i['title']} ({_clock(i['due'], tz)})" for i in data["today"][:3])
                     + (f" and {len(data['today']) - 3} more" if len(data["today"]) > 3 else ""))
    elif not data["overdue"]:
        lines.append("Nothing due today.")
    if data["tomorrow"]:
        lines.append(f"Tomorrow: {len(data['tomorrow'])} due")
    if data["new"]["summary"]:
        lines.append(f"New: {data['new']['summary']}")
    title = f"kampus — {s['label'].capitalize()}"
    return {"title": title, "body": "\n".join(lines),
            "urgency": "critical" if s["state"] in ("stuck", "behind") else "normal"}


def notify(note: dict) -> str | None:
    """Show it on the desktop; None when it went out, else why it didn't."""
    if sys.platform == "darwin":
        command = ["osascript", "-e", "on run argv", "-e",
                   "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run",
                   note["title"], note["body"]]
    elif shutil.which("notify-send"):
        command = ["notify-send", "--app-name=kampus", f"--urgency={note['urgency']}", note["title"], note["body"]]
    else:
        return "no notifier here (install libnotify's notify-send to get the brief as a notification)"
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return str(exc)
    return None if done.returncode == 0 else (done.stderr.strip() or f"{command[0]} exited with {done.returncode}")

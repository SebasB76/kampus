"""`kampus`: your university's LMS (its Canvas or its Moodle) from the terminal, or as tools for any agent.

    kampus login                    pick your university and connect your account: a Canvas token, or on Moodle
                                  your user and password (--username), a browser window you sign in to
                                  (--browser) or the link its app launch page gives
                                  (--university "name" or --url https://lms.your-university.edu skip the question)
    kampus status                   the token, its renewal, and the last read of the LMS
    kampus renew [--install | --uninstall]
    kampus logout
    kampus mcp                      MCP server over stdio (Claude Code, Codex, Cursor...)
    kampus mcp --http               ...or over HTTP at a secret address, for an agent elsewhere (through a tunnel)
    kampus skill                    print the Claude Code skill

    kampus brief [--notify] [--install [--at 07:00] | --uninstall]   today at a glance, as a notification too
    kampus week [--course X] [--week N | --weeks 1-6 | --exam]   a course's material by week, and what's due
    kampus plan [--open]            this week's plan, one must-do a day, as a page that updates on every sync
    kampus done <assignment> [--undo]   you handed it in outside the LMS: it leaves pending, radar and the plan
    kampus changes [--days N] [--peek]   what changed since you last asked (due dates moved, grades, files…)
    kampus radar [--days 14]        the next weeks: most urgent with a first step, clashes, how you're doing
    kampus standing [--target 70]   how you stand in each course and what you need on the rest to pass
    kampus attendance --course X --total 32 --min 70 --absent 6   how many more classes you can miss
    kampus courses | assignments | announcements | grades | people | messages | calendar | forums
    kampus files [list | download <id>... | read <id> --pages 3-5 | mirror [--to DIR] [--weeks 1-6]]
    kampus links | search "question" | sync [--material] | ocr

Human-readable by default; `--json` for agents. Reads only: the one write is the renewal
of the student's own token.
"""

from __future__ import annotations

import argparse
import getpass
import json
import logging
import os
import re
import secrets
import subprocess
import sys
from datetime import date
from importlib import resources
from pathlib import Path

from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from kampus import (PAUSED_KEY, REFUSED_KEY, Campus, attendance, brief, browser_login, changes, grading, materials,
                    mirror, moodle, moodle_sync, ocr, plan, planner, queries, renewal, schedule, search, timefmt,
                    universities, week)
from kampus.canvas import CanvasClient, CanvasError, InvalidTokenError
from kampus.config import (MOODLE, TOKEN_KEY, ConfigError, canvas_token, load_config, local_timezone, now_utc,
                         save_university, saved_university, secrets_path, update_secret_values)
from kampus import store
from kampus.store import connect, delete_meta, set_meta

ADDRESS = re.compile(r"https?://\S+|[\w-]+(\.[\w-]+)*\.[a-z]{2,}(:\d+)?(/\S*)?", re.IGNORECASE)
MOODLE_BROWSER_STEPS = """{host} signs you in with your university account, so the token comes from your browser:
  1. Sign in to {host} in your browser, as usual.
  2. Open this address in that same browser:
     {launch}
  3. A link to open the app shows up ("Click here if the app does not open automatically", or its translation).
     Right-click it → "Copy link address". It starts with moodlemobile://token=
  (With Chrome, Chromium, Brave or Edge installed, `kampus login --browser` does this for you.)
"""


class UsageError(Exception):
    pass


def _common() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(add_help=False)
    p.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help="JSON output (for agents)")
    p.add_argument("--offline", dest="offline", action="store_true", default=argparse.SUPPRESS,
                   help="use only the local copy, without reading the LMS")
    p.add_argument("--refresh", dest="refresh", action="store_true", default=argparse.SUPPRESS,
                   help="read the LMS even if the local copy is recent (an error if it can't)")
    return p


def build_parser() -> argparse.ArgumentParser:
    common = _common()
    parser = argparse.ArgumentParser(prog="kampus", parents=[common],
                                     description="Your university's LMS (Canvas or Moodle) from the terminal or from your agent.")
    sub = parser.add_subparsers(dest="cmd", required=True, metavar="command")

    p = sub.add_parser("login", parents=[common], help="pick your university and connect your LMS account")
    where = p.add_mutually_exclusive_group()
    where.add_argument("--university", dest="university", help="your university's name, so it isn't asked")
    where.add_argument("--url", help="address of your university's LMS (Canvas or Moodle), "
                                     "e.g. https://lms.your-university.edu")
    p.add_argument("--username", dest="username",
                   help="Moodle only: sign in with your username and password (the password is never saved)")
    p.add_argument("--browser", action="store_true",
                   help="Moodle only: sign in with your university account in a browser window kampus opens, and "
                        "take the app's token from it (needs Chrome, Chromium, Brave or Edge)")
    p.add_argument("--stdin", action="store_true",
                   help="read the token (or, with --username, the password) from standard input instead of asking")
    p.add_argument("--no-schedule", dest="no_schedule", action="store_true",
                   help="don't install the automatic renewal (only where the LMS kills tokens early)")
    sub.add_parser("logout", parents=[common], help="delete your tokens from the LMS and from this machine")
    sub.add_parser("status", parents=[common], help="your university, the token and its renewal")
    p = sub.add_parser("renew", parents=[common], help="renew the token now (what runs every 10 minutes)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--install", dest="install", action="store_true", help="schedule it every 10 minutes")
    group.add_argument("--uninstall", dest="uninstall", action="store_true", help="stop scheduling it")
    p = sub.add_parser("mcp", help="MCP server over stdio (or HTTP, with --http), to connect your agent")
    p.add_argument("--http", action="store_true",
                   help="serve over Streamable HTTP at a secret address instead of stdio")
    p.add_argument("--host", default="127.0.0.1", help="with --http: the address to listen on (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="with --http: the port (default 8765; 0 picks a free one)")
    p.add_argument("--new-secret", dest="new_secret", action="store_true",
                   help="with --http: a new secret address; the old one stops working")
    sub.add_parser("skill", help="print the Claude Code skill")

    sub.add_parser("courses", parents=[common], help="active courses")

    p = sub.add_parser("brief", parents=[common], help="today at a glance: what's due, what's new, how you're doing")
    p.add_argument("--course", dest="course")
    p.add_argument("--notify", action="store_true", help="also show it as a desktop notification")
    p.add_argument("--peek", action="store_true", help="don't mark what's new as seen by the brief")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--install", dest="install", action="store_true",
                       help="show it as a notification every morning (at 07:00, or --at)")
    group.add_argument("--uninstall", dest="uninstall", action="store_true", help="stop the morning notification")
    p.add_argument("--at", dest="at", default=schedule.DEFAULT_TIME, help="time of day for --install, HH:MM")

    p = sub.add_parser("week", parents=[common], help="a course's material by week: files, pages, what's due")
    p.add_argument("--course", dest="course")
    which = p.add_mutually_exclusive_group()
    which.add_argument("--week", dest="week", type=int, help="this week number (default: the current one)")
    which.add_argument("--weeks", dest="weeks", help="a range, e.g. 1-6")
    which.add_argument("--exam", action="store_true", help="the weeks the next exam covers (one course)")

    p = sub.add_parser("plan", parents=[common], help="this week's plan: one must-do a day, as a page that updates itself")
    p.add_argument("--open", dest="open", action="store_true", help="open the page in your browser")

    p = sub.add_parser("done", parents=[common],
                       help="you handed an assignment in outside the LMS: take it off pending, radar and the plan")
    p.add_argument("assignment", nargs="+", help="its id, or words of its name (\"taller 2\")")
    p.add_argument("--course", dest="course")
    p.add_argument("--undo", action="store_true", help="put it back as not handed in")

    p = sub.add_parser("changes", parents=[common], help="what changed since you last asked")
    p.add_argument("--course", dest="course")
    p.add_argument("--days", dest="days", type=float, help="everything of the last N days instead")
    p.add_argument("--peek", action="store_true", help="look without marking them as seen")

    p = sub.add_parser("assignments", parents=[common], help="work not handed in yet, by due date")
    p.add_argument("--course", dest="course", help="part of the course name or code")
    p.add_argument("--days", dest="days", type=int, help="only what's due in the next N days")

    p = sub.add_parser("radar", parents=[common], help="the next weeks at a glance, and how you're doing")
    p.add_argument("--course", dest="course")
    p.add_argument("--days", dest="days", type=int, default=14, help="how far ahead (default 14)")

    p = sub.add_parser("announcements", parents=[common], help="recent announcements")
    p.add_argument("--course", dest="course")
    p.add_argument("-n", dest="limit", type=int, default=10, help="how many (default 10)")

    p = sub.add_parser("grades", parents=[common], help="published grades")
    p.add_argument("--course", dest="course")

    p = sub.add_parser("standing", parents=[common], help="how you stand in each course and what you need to pass")
    p.add_argument("--course", dest="course")
    p.add_argument("--target", dest="target", type=float, help="the final grade to aim at, out of 100 "
                                                               "(default: the passing grade)")
    group = p.add_mutually_exclusive_group()
    group.add_argument("--scheme", dest="scheme", metavar="FILE",
                       help="save how one course is graded, from a JSON file ('-' reads standard input)")
    group.add_argument("--clear-scheme", dest="clear_scheme", action="store_true",
                       help="forget the saved scheme and go back to what the LMS says")
    group.add_argument("--find-scheme", dest="find_scheme", action="store_true",
                       help="look for the grading breakdown in the downloaded syllabus and course policies")

    p = sub.add_parser("attendance", parents=[common], help="how many more classes you can miss (you keep the count)")
    p.add_argument("--course", dest="course")
    p.add_argument("--total", dest="total", type=int, help="how many classes the course has in the term")
    limit = p.add_mutually_exclusive_group()
    limit.add_argument("--min", dest="min_percent", type=float, help="the minimum attendance, in percent (e.g. 70)")
    limit.add_argument("--max-absent", dest="max_absent", type=float,
                       help="or the most you may miss, in percent of the classes (e.g. 40)")
    p.add_argument("--absent", dest="absent", type=int, help="how many classes you have missed")
    p.add_argument("--missed", dest="missed", type=int, nargs="?", const=1, default=0,
                   help="add one missed class (or N) to the count")
    p.add_argument("--held", dest="held", type=int, help="how many classes have been held so far")
    p.add_argument("--unrecorded", dest="unrecorded", type=int,
                   help="classes held whose record you don't know yet (they give the worst case)")
    p.add_argument("--source", dest="source", help="where the minimum comes from, e.g. 'syllabus, page 2'")
    p.add_argument("--clear", dest="clear", action="store_true", help="forget this course's count")

    p = sub.add_parser("people", parents=[common], help="instructors, TAs and your groups")
    p.add_argument("--course", dest="course")

    p = sub.add_parser("messages", parents=[common], help="messages from instructors in the LMS inbox")
    p.add_argument("--course", dest="course")
    p.add_argument("-n", dest="limit", type=int, default=10, help="how many (default 10)")

    p = sub.add_parser("calendar", parents=[common], help="calendar events and peer reviews to do")
    p.add_argument("--course", dest="course")
    p.add_argument("--days", dest="days", type=int, default=30, help="the next N days (default 30)")

    p = sub.add_parser("forums", parents=[common], help="discussion forums of your courses")
    p.add_argument("--course", dest="course")

    p = sub.add_parser("files", parents=[common], help="the course material: list, download, read")
    p.add_argument("action", nargs="?", choices=["list", "download", "read", "mirror"], default="list")
    p.add_argument("ids", nargs="*", type=int, help="file ID (from `kampus files`)")
    p.add_argument("--course", dest="course")
    p.add_argument("--name", dest="name", help="part of the name, module, section or folder (e.g. 'week 3')")
    p.add_argument("--pages", dest="pages", help="for read: a page range, e.g. 3-5")
    p.add_argument("--to", dest="to", help="for mirror: the folder (default ~/Documents/kampus)")
    p.add_argument("--weeks", dest="weeks", help="for mirror: only these weeks, e.g. 3 or 1-6")
    p.add_argument("--dry-run", dest="dry_run", action="store_true", help="for mirror: say what it would copy")

    p = sub.add_parser("links", parents=[common], help="links outside the LMS (Dropbox, SharePoint, videos)")
    p.add_argument("--course", dest="course")
    p.add_argument("--name", dest="name", help="part of the title, module or address")

    p = sub.add_parser("search", parents=[common], help="search the downloaded material")
    p.add_argument("question", metavar="question")
    p.add_argument("--course", dest="course")
    p.add_argument("-n", dest="limit", type=int, default=5)

    p = sub.add_parser("sync", parents=[common], help="read the LMS now")
    p.add_argument("--material", action="store_true", help="also download and index each course's new syllabus")

    p = sub.add_parser("ocr", parents=[common], help="read the scanned pages still waiting, with OCR (uses tesseract)")
    p.add_argument("--minutes", dest="minutes", type=float, help="stop after N minutes (default: until done)")
    return parser


def _out(data, as_json: bool, render) -> None:
    if as_json:
        json.dump(data, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
    else:
        text = render(data)
        sys.stdout.write(text.rstrip() + "\n")


def _size(value) -> str:
    if not value:
        return ""
    return f"{value / 1024 / 1024:.1f} MB" if value >= 1024 * 1024 else f"{max(1, round(value / 1024))} KB"


CHANGE_ICON = {"new_assignment": "📝", "due_changed": "📅", "grade_posted": "✅", "grade_changed": "✏️",
               "comment_posted": "💬", "new_announcement": "📢", "new_file": "📄", "file_updated": "📄",
               "new_link": "🔗", "new_discussion": "💬", "discussion_reply": "↩️", "new_event": "🗓", "event_changed": "🗓",
               "new_message": "✉️", "new_notification": "🔔", "new_group": "👥", "peer_review_assigned": "🔍",
               "new_course": "🎓"}


def change_detail(c: dict, tz) -> str:
    """The one fact that matters about a change, as the student reads it."""
    kind = c["kind"]
    if kind == "due_changed":
        return f"{timefmt.human(c.get('previous_due_at'), tz)} → {timefmt.human(c.get('due_at'), tz)}"
    if kind in ("new_assignment", "peer_review_assigned"):
        return f"due {timefmt.human(c['due_at'], tz)}" if c.get("due_at") else "no due date"
    if kind in ("grade_posted", "grade_changed"):
        now = _grade(c.get("score"), c.get("grade"), c.get("points"))
        if kind == "grade_changed":
            return f"{_grade(c.get('previous_score'), c.get('previous_grade'), c.get('points'))} → {now}"
        return now
    if kind in ("new_event", "event_changed"):
        moved = f"{timefmt.human(c.get('previous_start'), tz)} → " if kind == "event_changed" else ""
        return moved + timefmt.human(c.get("start"), tz) + (f" · {c['location']}" if c.get("location") else "")
    if kind in ("new_announcement", "new_message", "new_notification"):
        text = " ".join((c.get("text") or "").split())
        text = text[:160].rstrip() + "…" if len(text) > 160 else text
        return f"{c['author']}: {text}" if c.get("author") else text
    if kind in ("new_file", "file_updated", "new_link"):
        return " · ".join(v for v in (c.get("module"), c.get("section")) if v)
    if kind == "discussion_reply":
        return "; ".join(f"{r.get('author') or 'someone'}: {' '.join((r.get('text') or '').split())[:100]}"
                         for r in c.get("replies") or [])
    if kind == "comment_posted":
        return "; ".join(" ".join((x.get("text") or "").split())[:120] for x in (c.get("feedback") or {}).get("comments", []))
    return ""


def render_changes(data, campus: Campus) -> str:
    tz = campus.cfg.tz
    since = timefmt.human(data["since"], tz) if data["since"] else None
    when = (f"since you last asked ({since})" if data["since_last_look"] and since
            else "since you last asked" if data["since_last_look"] else f"since {since}")
    if not data["changes"]:
        return f"Nothing new {when}."
    lines, course = [f"What changed {when}:"], None
    for c in sorted(data["changes"], key=lambda c: (c["course"] or "", c["id"])):
        if c["course"] != course:
            course = c["course"]
            lines.append(f"\n{course or 'Your account'}:")
        detail = change_detail(c, tz).strip()
        lines.append(f"  {CHANGE_ICON.get(c['kind'], '•')} {c['label'].capitalize()}: {c['title']}"
                     + (f" — {detail}" if detail else "") + (f"\n    {c['url']}" if c.get("url") else ""))
    return "\n".join(lines)


STATE_ICON = {"on_track": "✅", "behind": "⏰", "overloaded": "⚠", "stuck": "🆘"}
KIND_TAG = {"quiz": "quiz", "in_person": "in person", "exam": "exam", "event": "event", "peer_review": "peer review"}


def render_state(s: dict) -> str:
    return f"{STATE_ICON[s['state']]} {s['label'].capitalize()} ({s['reason']}). {s['action']}"


def _item_line(i: dict, campus: Campus) -> str:
    tags = [KIND_TAG[i["kind"]]] if i["kind"] in KIND_TAG else []
    if i["late"]:
        tags.append("LATE")
    if i["weight"]:
        tags.append(f"up to {_pts(i['weight'])} pts of the final")
    tag = f" [{', '.join(tags)}]" if tags else ""
    return (f"{timefmt.human(i['due'], campus.cfg.tz)} ({timefmt.until(i['due'], campus.now())}) — "
            f"{i['course']}: {i['title']}{tag}")


def render_radar(data, campus: Campus) -> str:
    tz = campus.cfg.tz
    lines = [render_state(data["status"])]
    u = data["most_urgent"]
    if u:
        lines += ["", f"Most urgent: {_item_line(u, campus)}", f"  First step: {u['first_step']}", f"  {u['url']}"]
    if data["clashes"]:
        lines += ["", "Clashes:"] + [f"  {timefmt.human(c['from'], tz)} → {timefmt.human(c['to'], tz)}: "
                                     f"{len(c['items'])} things ({', '.join(c['items'])})" for c in data["clashes"]]
    if data["items"]:
        lines += ["", f"Next {data['days']} days:"] + [f"  {_item_line(i, campus)}" for i in data["items"]]
    else:
        lines += ["", f"Nothing due in the next {data['days']} days."]
    if data["unconfirmed_dates"]:
        lines += ["", "Dates the announcements mention, with nothing due that day in the LMS (check them):"]
        lines += [f"  {u['date']} — {u['course']}: «{u['says']}» ({u['announcement']})" for u in data["unconfirmed_dates"]]
    return "\n".join(lines)


def render_brief(data, campus: Campus) -> str:
    tz = campus.cfg.tz
    day = date.fromisoformat(data["date"])
    lines = [f"{data['weekday']} {timefmt.MONTHS[day.month - 1]} {day.day}", render_state(data["status"])]
    for title, items in (("Overdue", data["overdue"]), ("Today", data["today"]), ("Tomorrow", data["tomorrow"])):
        if items:
            lines += ["", f"{title}:"] + [f"  {_item_line(i, campus)}" for i in items]
    if not (data["overdue"] or data["today"] or data["tomorrow"]):
        lines += ["", "Nothing due today or tomorrow."]
    u = data["most_urgent"]
    if u:
        lines += ["", f"Start with: {u['title']} ({u['course']}) — {u['first_step']}"]
    if data["clashes"]:
        c = data["clashes"][0]
        lines.append(f"Heads up: {len(c['items'])} things between {timefmt.human(c['from'], tz)} and "
                     f"{timefmt.human(c['to'], tz)}.")
    new = data["new"]
    if new["summary"]:
        lines += ["", f"New since {timefmt.human(new['since'], tz)}: {new['summary']}"]
        for c in new["highlights"][:8]:
            detail = change_detail(c, tz).strip()
            lines.append(f"  {CHANGE_ICON.get(c['kind'], '•')} {c['course'] or 'Your account'}: {c['title']}"
                         + (f" — {detail}" if detail else ""))
        if len(new["highlights"]) > 8:
            lines.append(f"  … and {len(new['highlights']) - 8} more: `kampus changes --days 1`")
    else:
        lines += ["", "Nothing new in your courses " + ("since the last brief." if new["since_last_brief"]
                                                        else "in the last day.")]
    if data["unconfirmed_dates"]:
        lines += ["", f"{len(data['unconfirmed_dates'])} date(s) in the announcements aren't in the LMS: "
                      "`kampus radar` lists them."]
    return "\n".join(lines)


def render_week(data, campus: Campus) -> str:
    tz, lines = campus.cfg.tz, []
    if isinstance(data, dict):
        e, p = data["exam"], data["previous_exam"]
        lines += [f"Next exam: {e['title']}, {timefmt.human(e['due'], tz)}. It likely covers weeks "
                  f"{data['weeks'][0]} to {data['weeks'][1]}" + (f" (since {p['title']})." if p else "."),
                  "Check the announcements: when the instructor says what it covers, that wins.", ""]
        data = data["courses"]
    for c in data:
        if not c["weeks"]:
            lines += [f"{c['course']}: {c.get('note') or 'nothing to show.'}", ""]
            continue
        basis = "by the module names" if c["basis"] == "names" else "by date, from the term's start"
        for w in c["weeks"]:
            span = ""
            if w["from"]:
                a, b = date.fromisoformat(w["from"]), date.fromisoformat(w["to"])
                span = f" ({timefmt.MONTHS[a.month - 1]} {a.day} – {timefmt.MONTHS[b.month - 1]} {b.day})"
            now = " · this week" if w["week"] == c["current_week"] else ""
            if not (w["files"] or w["items"] or w["due"]):
                lines.append(f"{c['course']} — week {w['week']}{span}{now}: nothing in the LMS.")
                continue
            lines.append(f"{c['course']} — week {w['week']}{span}{now}, {basis}")
            for f in w["files"]:
                state = f"{f['pages']} pages, downloaded" if f["downloaded"] and f["pages"] else \
                    "downloaded" if f["downloaded"] else "not downloaded"
                lines.append(f"  📄 {f['file']} ({state}) — id {f['file_id']}")
            for i in w["items"]:
                lines.append(f"  {'▶' if i['kind'] == 'video' else '🔗' if i['kind'] == 'link' else '•'} "
                             f"{i['title']} ({i['kind']})" + (f"\n    {i['url']}" if i.get("url") else ""))
            for a in w["due"]:
                lines.append(f"  📝 Due {timefmt.human(a['due'], tz)}: {a['title']}" + (" ✓" if a["submitted"] else ""))
            lines.append("")
    missing = [f["file_id"] for c in data for w in c["weeks"] for f in w["files"] if not f["downloaded"]]
    if missing:
        lines.append(f"To read them: kampus files download {' '.join(map(str, missing[:12]))}")
    return "\n".join(lines)


def render_plan(data, campus: Campus) -> str:
    lines = [render_state(data["status"]), ""]
    for n, d in enumerate(data["days"]):
        day = date.fromisoformat(d["date"])
        label = "Today" if n == 0 else "Tomorrow" if n == 1 else f"{d['weekday'][:3]} {day.day}"
        m = d["must_do"]
        lines.append(f"{label:>9}: " + (f"{m['action']} — {m['course']}" if m else "nothing must get done"))
        others = [i for i in d["due"] if not (m and i["id"] == m["id"] and i["kind"] == m["item_kind"])]
        lines += [f"{'':>11}also: {i['title']} ({i['course']})" for i in others]
    if data["later"]:
        lines += ["", "After this week: " + "; ".join(i["title"] for i in data["later"])]
    lines += ["", f"The page: {data['path']} (it updates on every sync)"]
    return "\n".join(lines)


def render_courses(rows) -> str:
    if not rows:
        return "You have no active courses."
    lines = []
    for c in rows:
        score = f" · current score {c['current_score']:g}" if c["current_score"] is not None else ""
        lines.append(f"• {c['name']} ({c['code'] or 'no code'}){score}\n  {c['url']}")
    return "\n".join(lines)


def render_tasks(rows, campus: Campus) -> str:
    if not rows:
        return "Nothing pending. 🎉"
    now, tz = campus.now(), campus.cfg.tz
    lines = []
    for t in rows:
        if t["due"]:
            when = f"{timefmt.human(t['due'], tz)} ({timefmt.until(t['due'], now)})"
        else:
            when = "no due date"
        flags = []
        if t["late"]:
            flags.append("LATE")
        if t["delivery"] != queries.CANVAS_SUBMISSION:
            flags.append(queries.DELIVERY_LABEL[t["delivery"]])
        flag = f" [{', '.join(flags)}]" if flags else ""
        lines.append(f"• {when} — {t['course']}: {t['assignment']}{flag}\n  {t['url']}")
    return "\n".join(lines)


def render_announcements(rows, campus: Campus) -> str:
    if not rows:
        return "No announcements."
    blocks = []
    for a in rows:
        text = (a["text"] or "").strip()
        if len(text) > 400:
            text = text[:400].rstrip() + "…"
        extra = "".join(f"\n  📎 {f['file']} (file {f['file_id']})" for f in a["files"]) + "".join(
            f"\n  🔗 {link['title']} ({link['kind']}; {_link_state(link)})" for link in a["links"])
        blocks.append(f"• {timefmt.human(a['posted'], campus.cfg.tz)} — {a['course']}: {a['title']}"
                      f"{' (' + a['author'] + ')' if a['author'] else ''}\n  {text}{extra}\n  {a['url']}")
    return "\n\n".join(blocks)


BASIS_LABEL = {grading.SAVED: "the scheme you saved", grading.CANVAS_WEIGHTED: "the LMS's weighted groups",
               grading.CANVAS_POINTS: "points, as the LMS adds them", grading.MOODLE_POINTS: "points, as the LMS adds them"}


def _pts(value) -> str:
    return "—" if value is None else f"{value:.1f}".rstrip("0").rstrip(".")


def render_standing(rows) -> str:
    if not rows:
        return "No courses."
    blocks = []
    for r in rows:
        goal = f"{'pass' if r['target'] == r['passing_grade'] else 'reach'} {_pts(r['target'])}"
        lines = [f"{r['course']} (by {BASIS_LABEL[r['basis']]})"]
        v = r["verdict"]
        if v == "nothing_to_grade":
            lines.append("  Nothing graded and nothing to grade in the LMS yet.")
        elif v == "no_grades":
            lines.append(f"  No grades yet. To {goal} you need {_pts(r['needed_on_remaining'])} % on average.")
        else:
            current = f" (an average of {_pts(r['current_percent'])} %)" if r["current_percent"] is not None else ""
            lines.append(f"  Secured {_pts(r['secured'])} of the {_pts(r['graded_share'])} points graded so far"
                         f"{current}; {_pts(r['remaining'])} points still to grade.")
            if v == "reached":
                lines.append(f"  ✅ You already have what it takes to {goal}, whatever happens with the rest.")
            elif v == "reachable":
                lines.append(f"  To {goal} you need {_pts(r['needed_on_remaining'])} % on what's left "
                             f"(at most you can reach {_pts(r['max_possible'])}).")
            else:
                lines.append(f"  ⚠ Even with 100 % on what's left you reach {_pts(r['max_possible'])}, short of "
                             f"{_pts(r['target'])}. Ask your instructor about a make-up or improvement exam.")
        if r["passing_assumed"] and r["target"] == r["passing_grade"]:
            lines.append(f"  (Passing grade assumed at {_pts(r['passing_grade'])}: set [grades] passing_grade in "
                         "config.toml if yours differs.)")
        for c in r["components"] if r["basis"] in (grading.SAVED, grading.CANVAS_WEIGHTED) else []:
            avg = f"{_pts(c['average'])} % on the {_pts(c['graded_share'])} % graded" if c["average"] is not None \
                else "nothing graded yet"
            lines.append(f"  • {c['name']} ({_pts(c['weight'])} %): {avg}")
        if r["unassigned"]:
            lines.append("  ❓ Not in any part of the scheme: " + ", ".join(u["name"] for u in r["unassigned"]))
        lines += [f"  ⚠ {w}" for w in r["warnings"]]
        if r["sources"]:
            lines.append("  Source: " + "; ".join(r["sources"]))
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def render_scheme_candidates(data) -> str:
    lines = []
    for p in data["pages"]:
        lines.append(f"• {p['file']}, page {p['page']} ({p['course']}, file {p['file_id']})")
        lines += [f"    {line}" for line in p["lines"][:12]]
    if data["not_downloaded"]:
        lines.append("Not downloaded yet (`kampus files download <id>`), they may hold it:")
        lines += [f"  {f['file_id']}  {f['file']} ({f['course']})" for f in data["not_downloaded"]]
    return "\n".join(lines) or ("No grading breakdown in the downloaded material. Download the syllabus or the "
                                 "course policies first (`kampus files --name syllabus`).")


ATTENDANCE_STATUS = {"ok": "✓", "tight": "⚠", "at_limit": "⚠", "over": "❌", "incomplete": "?"}


def render_attendance(rows) -> str:
    if not rows:
        return ("No attendance counts yet. Start one: kampus attendance --course X --total 32 --min 70 --absent 0")
    blocks = []
    for r in rows:
        head = f"{ATTENDANCE_STATUS[r['status']]} {r['course']}"
        if r["status"] == "incomplete":
            blocks.append(f"{head}\n  {r['note']}")
            continue
        lines = [head, f"  Missed {r['absent']} of the {r['allowed_absences']} you may miss "
                       f"(attend at least {r['must_attend']} of {r['total']}, {_pts(r['min_percent'])} %)."]
        if r["status"] == "over":
            lines.append("  You are past the limit: talk to your instructor now.")
        elif r["unrecorded"]:
            lines.append(f"  You can still miss {r['can_still_miss']}; {r['can_still_miss_worst']} if the "
                         f"{r['unrecorded']} class(es) not on record count as absences.")
        else:
            lines.append(f"  You can still miss {r['can_still_miss']}.")
        if r.get("classes_left") is not None:
            lines.append(f"  {r['classes_left']} class(es) left"
                         + (f"; {_pts(r['attendance_so_far'])} % attended so far." if "attendance_so_far" in r else "."))
        if r["source"]:
            lines.append(f"  Minimum from: {r['source']}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def render_people(rows) -> str:
    role = {"teacher": "instructor", "ta": "TA"}
    blocks = []
    for c in rows:
        lines = [c["course"]]
        lines += [f"  • {r['name']} ({role.get(r['role'], r['role'])})" + (f" · {r['email']}" if r["email"] else "")
                  for r in c["staff"]] or ["  (no instructors visible)"]
        lines += [f"  👥 {g['name']}: {', '.join(g['members']) or 'just you'}" for g in c["groups"]]
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks) or "You have no active courses."


def render_inbox(rows, campus: Campus) -> str:
    if not rows:
        return "No messages from instructors."
    blocks = []
    for m in rows:
        where = f"{m['course']}: " if m["course"] else ""
        who = f" ({m['author']})" if m["author"] else ""
        icon = "🔔" if m["kind"] == "notification" else "•"
        blocks.append(f"{icon} {timefmt.human(m['at'], campus.cfg.tz)} — {where}{m['subject'] or '(no subject)'}{who}\n"
                      f"  {m['text'] or ''}" + "".join(f"\n  📎 {f['name']}" for f in m["files"])
                      + (f"\n  {m['url']}" if m.get("url") else ""))
    return "\n\n".join(blocks)


def render_calendar(data, campus: Campus) -> str:
    lines = [f"• {timefmt.human(e['start'], campus.cfg.tz)} — {e['course']}: {e['title']}"
             + (f" · {e['location']}" if e["location"] else "") for e in data["events"]]
    lines += [f"• 🔍 {timefmt.human(r['due'], campus.cfg.tz) if r['due'] else 'no date'} — {r['course']}: "
              f"review a classmate in {r['title']}" for r in data["peer_reviews"]]
    return "\n".join(lines) or "Nothing on the calendar."


def render_discussions(rows, campus: Campus) -> str:
    if not rows:
        return "No forums."
    out = []
    for d in rows:
        facts = [f"due {timefmt.human(d['due'], campus.cfg.tz)}" if d["due"] else "",
                 "graded" if d["graded"] else "",
                 {True: "you posted", False: "you haven't posted", None: ""}[d["participated"]],
                 f"{d['replies_to_you']} repl{'y' if d['replies_to_you'] == 1 else 'ies'} to you" if d["replies_to_you"] else ""]
        out.append(f"• {d['course']}: {d['title']}" + "".join(f" · {f}" for f in facts if f) + f"\n  {d['url']}")
    return "\n".join(out)


def _grade(value, grade, points) -> str:
    if value is None:
        return grade or "—"
    score = f"{value:g}" + (f"/{points:g}" if points else "")
    return score + (f" ({grade})" if grade and grade != f"{value:g}" else "")


def render_grades(rows) -> str:
    if not rows:
        return "No courses."
    blocks = []
    for c in rows:
        head = f"{c['course']}"
        if c["current_score"] is not None:
            head += f" — current score {c['current_score']:g}"
        lines = [head]
        if not c["assignments"]:
            lines.append("  (no grades published)")
        for t in c["assignments"]:
            late = f" (−{t['late_penalty']:g} late penalty)" if t.get("late_penalty") else ""
            lines.append(f"  • {t['assignment']}: {_grade(t['score'], t['grade'], t['points'])}{late}")
        blocks.append("\n".join(lines))
    return "\n\n".join(blocks)


def render_files(rows, max_mb: float) -> str:
    if not rows:
        return "No files."
    lines = []
    current = None
    for f in rows:
        if f["course"] != current:
            current = f["course"]
            lines.append(f"{current}:")
        where = " · ".join(v for v in (f["module"], f["section"], f["folder"]) if v)
        where = f" [{where}]" if where else ""
        copy = f", copy of {f['copy_of']}" if f["copy_of"] else ""
        lines.append(f"  {f['id']}  {f['file']}{where} {_size(f['size'])} ({queries.file_state(f, max_mb)}{copy})")
    return "\n".join(lines)


def _link_state(r) -> str:
    if r["access"] != queries.PUBLIC:
        return f"link only: {r['reason']}"
    if r["reason"]:
        return f"doesn't open: {r['reason']}"
    return f"opened, file {r['file_id']}" if r["file_id"] is not None else "tried without your account"


def render_links(rows) -> str:
    if not rows:
        return "No links."
    return "\n".join(f"• {r['course']}: {r['title'] or r['url']} ({r['kind']}; {_link_state(r)})"
                     f"{' [' + r['module'] + ']' if r['module'] else ''}\n  {r['url']}" for r in rows)


def render_downloads(rows) -> str:
    return "\n".join(f"✓ {r['file']} → {r['local_path']}" if r.get("local_path") else f"✗ {r['file']}: {r['error']}"
                     for r in rows) or "Nothing to download."


def render_read(data) -> str:
    lines = [f"{data['file']} — {data['course']}", data["url"], ""]
    if not data["content"]:
        lines.append(f"(no indexed text; download it first with `kampus files download {data['id']}`)")
    for page in data["content"]:
        lines.append(f"--- {data['unit']} {page['page']} ---")
        lines.append(page["text"])
    return "\n".join(lines)


def render_search(rows) -> str:
    if not rows:
        return "Nothing found in the indexed material."
    return "\n\n".join(
        f"{i}. {r['file']} — {r['unit']} {r['page']} ({r['course']})\n   {r['snippet']}\n   {r['url']}"
        for i, r in enumerate(rows, start=1)
    )


def render_sync(report) -> str:
    text = (f"Done: read {report['courses']} courses, {report['changes']} new changes, "
            f"{report['requests']} requests to the LMS.")
    for w in report["warnings"]:
        text += f"\n⚠ {w}"
    return text


def render_ocr(data) -> str:
    if data["engine"] is None:
        return ("No OCR engine: install tesseract with its English and Spanish models (for example "
                "`sudo apt install tesseract-ocr tesseract-ocr-eng tesseract-ocr-spa` or `brew install tesseract-lang`). "
                f"Scanned pages stay images; {data['pending']} wait for OCR.")
    if data["read"] is None:
        return "Another OCR run is going; try again in a few minutes."
    return (f"Read {data['read']} scanned page(s) with OCR ({data['engine']})"
            + (f"; {data['pending']} left." if data["pending"] else "; none left."))




def render_status(data) -> str:
    on_moodle = data["lms"] == MOODLE
    lines = [f"University: {data['university']} ({'Moodle' if on_moodle else 'Canvas'}, {data['url']})"]
    if not data["token_saved"]:
        return lines[0] + "\nNo token saved. Run `kampus login`."
    if data["chain_cut"]:
        lines.append("❌ The LMS refused your token. Run `kampus login` again." if on_moodle
                     else "❌ The LMS refused your token. Create a new one and run `kampus login`.")
    elif on_moodle:
        lines.append("✓ Token saved: the same one the Moodle app uses. Your university decides how long it lasts; "
                     "when it stops working, run `kampus login` again.")
    elif not data["renews"]:
        lines.append("✓ Token saved. It lasts until the date you chose when you created it; no renewal needed.")
    elif data["server_fixed"]:
        lines.append("✓ Token saved. The LMS no longer kills tokens early: no renewal needed.")
    elif data["renewed_at"]:
        lines.append(f"✓ Token renewed {timefmt.human(data['renewed_at'], data['tz'])}; "
                     f"it renews after {data['renew_after_minutes']} minutes.")
    else:
        lines.append("⚠ Token saved, but it has never been renewed yet: run `kampus renew`.")
    if data["renews"]:
        lines.append(f"Automatic renewal: {data['schedule'] or 'not installed (`kampus renew --install`)'}")
    lines.append(f"Morning brief: {data['brief'] or 'off (`kampus brief --install`)'}")
    lines.append(f"Last read of the LMS: {timefmt.human(data['last_sync'], data['tz']) if data['last_sync'] else 'never'}")
    return "\n".join(lines)


def render_renewal(result: renewal.RenewalResult | None) -> str:
    if result is None:
        return "Another renewal is running right now."
    if result.chain_cut:
        return "❌ The LMS refused your token: the chain broke. Create a new one and run `kampus login`."
    if result.server_fixed:
        return "✓ The LMS no longer kills tokens early; renewal turned itself off."
    if result.renewal_error:
        return f"Token saved, but renewing it failed this time ({result.renewal_error}). It retries on the next pass."
    return "✓ Token renewed." if result.renewed else "✓ The token is still fresh; no renewal needed."


def _token_saved(lms: str) -> bool:
    try:
        return bool(renewal.load_secret_values().get(TOKEN_KEY[lms]))
    except ConfigError:
        return False


def _keep_alive(cfg) -> None:
    """Every command renews the token when it is due, so a student who uses it often never loses the chain."""
    if not _token_saved(cfg.lms):
        return
    try:
        renewal.maintain(cfg, now_utc(), wait=False)
    except renewal.RenewalError as exc:
        print(f"⚠ Couldn't renew the token ({exc}).", file=sys.stderr)


def _refresh(campus: Campus, args) -> None:
    if getattr(args, "offline", False):
        return
    if getattr(args, "refresh", False):
        campus.sync()  # fresh data was asked for: the saved copy is no answer
        return
    try:
        campus.ensure_fresh()
    except (CanvasError, ConfigError) as exc:
        if queries.courses(campus.conn):
            print(f"⚠ Couldn't refresh from the LMS ({exc}); showing the last saved data.",
                  file=sys.stderr)
        else:
            raise


def _parse_range(value: str | None) -> tuple[int | None, int | None]:
    if not value:
        return None, None
    first, _, last = value.partition("-")
    return int(first), int(last or first)


def _ask(prompt: str) -> str:
    sys.stderr.write(prompt)
    sys.stderr.flush()
    return sys.stdin.readline().strip()


def university_at(address: str) -> universities.University:
    """The university whose campus is at this address: one kampus has a pack for, a Moodle (it says so itself to
    anyone who asks), and otherwise a Canvas."""
    try:
        url = universities.normalize_url(address)
    except ValueError:
        raise UsageError(f"That doesn't look like an address: {address}") from None
    found = universities.by_url(url) or universities.detect_moodle(address)
    if found is None:
        return universities.University(name=urlsplit(url).netloc, canvas_url=url)
    if found.host != urlsplit(url).netloc:  # the token must go where the student pointed, not where that site says
        raise UsageError(f"That Moodle says its address is {found.canvas_url}. If it's your university's, "
                         f"run `kampus login --url {found.canvas_url}`.")
    return found


def choose_university(args) -> universities.University | None:
    """The university this login is for; None keeps the one already saved."""
    if args.url:
        return university_at(args.url)
    words = args.university
    if not words:
        try:
            load_config()
            return None
        except ConfigError:
            pass
        if args.stdin:
            raise UsageError("Tell me your university: `kampus login --university \"name\"` or `--url https://…`.")
        words = _ask("Which university? (its name, or the address of its LMS) ")
    if ADDRESS.fullmatch(words.strip()):
        return university_at(words)
    try:
        found = universities.search(words)
    except universities.DirectoryError as exc:
        raise UsageError(f"{exc} Pass your LMS address with `--url https://…`.") from None
    if not found:
        raise UsageError(f"Couldn't find \"{words}\". Try another name, or pass your LMS address "
                         "(the one you open in your browser) with `--url https://…`. That's also how Moodle works.")
    if len(found) == 1:
        return found[0]
    listing = "\n".join(f"  {i}. {u.name} ({u.host})" for i, u in enumerate(found, start=1))
    if args.stdin:
        raise UsageError(f"\"{words}\" matches several; run it again with `--url`:\n{listing}")
    answer = _ask(f"{listing}\nWhich one? (1-{len(found)}) ")
    if not answer.isdigit() or not 1 <= int(answer) <= len(found):
        raise UsageError("You didn't pick one; run `kampus login` again.")
    return found[int(answer) - 1]


def _profile_timezone(cfg) -> str | None:
    """The time zone the student set in Canvas, when it is one this computer knows."""
    try:
        name = str(CanvasClient(cfg.canvas_url, canvas_token()).get("users/self/profile").get("time_zone") or "")
        ZoneInfo(name)
    except (CanvasError, AttributeError, KeyError, ValueError):  # a hidden profile or an unknown zone leaves UTC
        return None
    return name


def _moodle_token(args, cfg, site: dict) -> str:
    """The app's token, by whichever way this student can get one. A password is asked for here, exchanged and
    dropped: only the token is ever kept."""
    host = urlsplit(cfg.url).netloc
    if args.browser:
        if args.username or args.stdin:
            raise UsageError("`--browser` signs you in in the browser: leave out `--username` and `--stdin`.")
        return browser_login.token(cfg.url, site, say=lambda text: print(text, file=sys.stderr, flush=True))
    if args.username:
        try:
            password = sys.stdin.readline().rstrip("\n") if args.stdin else getpass.getpass(
                f"Password for {args.username} at {host} (never saved): ")
        except EOFError:
            password = ""
        return moodle.request_token(cfg.url, args.username, password)
    if args.stdin:
        return moodle.pasted_token(sys.stdin.readline())
    in_browser = site.get("typeoflogin") in (moodle.LOGIN_BROWSER, moodle.LOGIN_EMBEDDED_BROWSER)
    username = "" if in_browser else _ask(
        f"Your {host} username (Enter if you sign in with Google, Microsoft or your university account): ")
    if username:
        return moodle.request_token(cfg.url, username, getpass.getpass("Your password (never saved): "))
    passport = secrets.token_hex(8)
    sys.stderr.write(MOODLE_BROWSER_STEPS.format(host=host, launch=moodle.launch_url(cfg.url, site, passport)))
    return moodle.pasted_token(getpass.getpass("Paste that address here (hidden while you paste): "),
                               base_url=cfg.url, passport=passport)


def _moodle_timezone(client: moodle.MoodleClient, me: int) -> str | None:
    """The zone in the student's Moodle profile. Most leave it at "the site's", which Moodle does not tell: the
    computer's own stands in."""
    try:
        name = str(client.call("core_user_get_users_by_field", {"field": "id", "values": [me]})[0].get("timezone"))
        ZoneInfo(name)
    except (CanvasError, AttributeError, LookupError, TypeError, ValueError):
        return local_timezone()
    return name


def moodle_login(args, cfg) -> int:
    as_json = getattr(args, "json", False)
    site = moodle.public_config(cfg.url)
    if site is None:
        raise UsageError(f"{cfg.url} doesn't answer like a Moodle. Pass the address you open in your browser with "
                         "`kampus login --url https://…`.")
    if not site.get("enablemobilewebservice"):
        raise UsageError(f"{cfg.university} has the Moodle app services turned off, and those are what kampus uses "
                         "to read the LMS. Only your university's administrators can turn them on.")
    token = _moodle_token(args, cfg, site)
    client = moodle.MoodleClient(cfg.url, token)
    try:
        me = client.call("core_webservice_get_site_info")["userid"]
    except InvalidTokenError:
        raise UsageError("Moodle didn't accept that token. If you copied it from the browser, copy the whole address.") from None
    update_secret_values({TOKEN_KEY[MOODLE]: token})
    conn = connect(cfg.db_path)
    try:
        set_meta(conn, moodle_sync.USER_ID, str(me))
        delete_meta(conn, REFUSED_KEY, PAUSED_KEY)
        conn.commit()
    finally:
        conn.close()
    if not saved_university().get("timezone") and (zone := _moodle_timezone(client, me)):
        save_university(cfg.url, cfg.university, zone, MOODLE)
        cfg = load_config()
    campus = Campus(cfg=cfg, explicit=True)
    note = ""
    try:
        courses = campus.sync().courses
    except CanvasError as exc:
        courses, note = None, f"\n⚠ Couldn't read the LMS yet ({exc})."
    finally:
        campus.close()
    read = f"\n✓ Read your {courses} courses." if courses is not None else ""
    _out({"saved": True, "university": cfg.university, "lms": cfg.lms, "url": cfg.url, "canvas_url": cfg.url,
          "timezone": str(cfg.tz), "renewed": False, "renewal_error": None, "courses": courses}, as_json,
         lambda d: f"✓ {cfg.university} (Moodle): token verified and saved in {secrets_path()}.\n"
                   "✓ It's the same token the Moodle app uses. Your university decides how long it lasts; when it "
                   f"stops working, run `kampus login` again.{read}{note}")
    return 0


def login(args) -> int:
    as_json = getattr(args, "json", False)
    chosen = choose_university(args)
    if chosen is not None:
        save_university(chosen.canvas_url, chosen.name, chosen.timezone, chosen.lms)
    cfg = load_config()
    if cfg.lms == MOODLE:
        return moodle_login(args, cfg)
    if args.username or args.browser:
        flag = "--username" if args.username else "--browser"
        raise UsageError(f"`{flag}` is for Moodle. Canvas uses a token: run `kampus login` without it.")
    try:
        token = sys.stdin.readline() if args.stdin else getpass.getpass(
            f"Paste your Canvas token ({urlsplit(cfg.canvas_url).netloc} → Account → Settings → "
            "+ New Access Token): ")
    except EOFError:
        token = ""
    result = renewal.reseed(cfg, token, now_utc())
    if not saved_university().get("timezone") and (zone := _profile_timezone(cfg)):
        save_university(cfg.canvas_url, cfg.university, zone)
        cfg = load_config()
    renews = cfg.token_lifetime is not None
    note = "\n" + schedule.install() if renews and not args.no_schedule else ""
    campus = Campus(cfg=cfg, explicit=True)
    try:
        courses = campus.sync().courses
    except CanvasError as exc:
        courses, note = None, note + f"\n⚠ Couldn't read the LMS yet ({exc})."
    finally:
        campus.close()
    read = f"\n✓ Read your {courses} courses." if courses is not None else ""
    kept = (render_renewal(result) if renews
            else "✓ It lasts until the date you chose when you created it; when it expires, create another and run "
                 "`kampus login`.")
    _out({"saved": True, "university": cfg.university, "lms": cfg.lms, "url": cfg.url, "canvas_url": cfg.canvas_url,
          "timezone": str(cfg.tz), "renewed": result.renewed, "renewal_error": result.renewal_error or None, "courses": courses}, as_json,
         lambda d: f"✓ {cfg.university}: token verified and saved in {secrets_path()}.\n{kept}{read}{note}")
    return 0


def account(args) -> int:
    """login, logout, status and renew: the university, the token and its renewal."""
    as_json = getattr(args, "json", False)
    if args.cmd == "login":
        return login(args)
    cfg = load_config()
    if args.cmd == "logout":
        # Moodle's token is the one its app holds on the student's phone: revoking it would log them out there.
        on_moodle = cfg.lms == MOODLE
        deleted = renewal.revoke(cfg, now_utc()) if not on_moodle and _token_saved(cfg.lms) else 0
        secrets_path().unlink(missing_ok=True)
        removed = schedule.uninstall()
        if schedule.installed(schedule.BRIEF):
            removed += " " + schedule.uninstall(schedule.BRIEF)
        _out({"revoked": deleted}, as_json,
             lambda d: ("Done: deleted the token from this machine. It stays alive on Moodle, because it's the same "
                        "one the Moodle app on your phone uses." if on_moodle else
                        f"Done: deleted {deleted} token(s) from the LMS and the token on this machine. {removed}"))
        return 0
    if args.cmd == "renew":
        if cfg.token_lifetime is None:
            _out({"renewed": False, "chain_cut": False, "needed": False}, as_json,
                 lambda d: "Your LMS doesn't kill tokens early: nothing to renew.")
            return 0
        if args.install:
            message = schedule.install()
            _out({"schedule": schedule.installed()}, as_json, lambda d: message)
            return 0
        if args.uninstall:
            message = schedule.uninstall()
            _out({"schedule": None}, as_json, lambda d: message)
            return 0
        result = renewal.maintain(cfg, now_utc())
        _out({"renewed": bool(result and result.renewed), "chain_cut": bool(result and result.chain_cut)},
             as_json, lambda d: render_renewal(result))
        return 1 if result and result.chain_cut else 0
    conn = connect(cfg.db_path)
    try:
        meta = {r["key"]: r["value"] for r in conn.execute("SELECT key, value FROM meta")}
    finally:
        conn.close()
    saved = _token_saved(cfg.lms)
    fingerprint = renewal.token_fingerprint(renewal.load_secret_values().get(TOKEN_KEY[cfg.lms], "")) if saved else None
    data = {"university": cfg.university, "lms": cfg.lms, "url": cfg.url, "canvas_url": cfg.canvas_url,
            "token_saved": saved,
            "renews": cfg.token_lifetime is not None,
            "renew_after_minutes": int(cfg.token_lifetime.total_seconds() * 2 / 3 // 60) if cfg.token_lifetime else None,
            "chain_cut": saved and meta.get(renewal.REFUSED_KEY) == fingerprint,
            "server_fixed": meta.get(renewal.DISABLED) == "server-fixed",
            "renewed_at": meta.get(renewal.CURRENT_CREATED) if meta.get(renewal.CURRENT_FINGERPRINT) == fingerprint
            else None,
            "schedule": schedule.installed(), "brief": schedule.installed(schedule.BRIEF),
            "last_sync": meta.get("last_sync")}
    _out(data, as_json, lambda d: render_status({**d, "tz": cfg.tz}))
    return 0


def run(args, campus: Campus) -> int:
    as_json = getattr(args, "json", False)
    cmd = args.cmd

    if cmd == "sync":
        report = campus.sync(materials=args.material)
        data = {"courses": report.courses, "changes": report.events, "requests": report.requests,
                "first_sync": report.first_sync, "warnings": report.warnings}
        _out(data, as_json, render_sync)
        return 0

    if cmd == "ocr":
        materials.backfill(campus.conn)  # what was indexed before OCR existed
        eng = ocr.engine(campus.cfg.data_dir)
        read = campus.read_scans(seconds=args.minutes * 60 if args.minutes else None) if eng else 0
        data = {"engine": f"tesseract, {eng.languages}" if eng else None, "read": read,
                "pending": queries.ocr_waiting(campus.conn)}
        _out(data, as_json, render_ocr)
        return 0

    if cmd == "brief" and (args.install or args.uninstall):
        return brief_schedule(args)

    if cmd not in ("search", "attendance") and not (cmd == "files" and args.action == "read"):
        _refresh(campus, args)
    conn = campus.conn
    ids = queries.course_ids(conn, getattr(args, "course", None))

    if cmd == "courses":
        _out(queries.courses(conn), as_json, render_courses)
    elif cmd == "radar":
        _out(planner.radar(conn, campus.now(), campus.cfg.tz, campus.cfg.lms, campus.cfg.passing_grade, ids,
                           days=args.days), as_json, lambda d: render_radar(d, campus))
    elif cmd == "week":
        return week_command(args, campus, ids)
    elif cmd == "plan":
        return plan_command(args, campus)
    elif cmd == "done":
        return done_command(args, campus, ids)
    elif cmd == "brief":
        data = brief.brief(conn, campus.now(), campus.cfg.tz, campus.cfg.lms, campus.cfg.passing_grade, ids,
                           peek=args.peek)
        if args.notify:
            failed = brief.notify(data["notification"])
            data["notified"] = failed is None
            if failed:
                print(f"⚠ Couldn't show the notification: {failed}", file=sys.stderr)
        _out(data, as_json, lambda d: render_brief(d, campus))
    elif cmd == "changes":
        _out(changes.since_last_look(conn, campus.now(), ids, days=args.days, peek=args.peek), as_json,
             lambda d: render_changes(d, campus))
    elif cmd == "assignments":
        _out(queries.pending(conn, campus.now(), ids, days=args.days), as_json, lambda r: render_tasks(r, campus))
    elif cmd == "announcements":
        _out(queries.announcements(conn, ids, limit=args.limit), as_json, lambda r: render_announcements(r, campus))
    elif cmd == "grades":
        _out(queries.grades(conn, ids), as_json, render_grades)
    elif cmd == "standing":
        return standing(args, campus, ids)
    elif cmd == "attendance":
        return attendance_command(args, campus, ids)
    elif cmd == "people":
        _out(queries.people(conn, ids), as_json, render_people)
    elif cmd == "messages":
        _out(queries.inbox(conn, ids, limit=args.limit), as_json, lambda r: render_inbox(r, campus))
    elif cmd == "calendar":
        _out(queries.calendar(conn, campus.now(), ids, days=args.days), as_json, lambda r: render_calendar(r, campus))
    elif cmd == "forums":
        _out(queries.discussions(conn, ids), as_json, lambda r: render_discussions(r, campus))
    elif cmd == "links":
        _out(queries.links(conn, ids, args.name), as_json, render_links)
    elif cmd == "search":
        _out(search.search(conn, args.question, course_ids=ids, limit=args.limit), as_json, render_search)
    elif cmd == "files":
        if args.action == "list":
            _out(queries.files(conn, ids, args.name), as_json, lambda r: render_files(r, campus.cfg.max_file_mb))
        elif args.action == "mirror":
            return mirror_command(args, campus, ids)
        elif args.action == "read":
            if len(args.ids) != 1:
                raise UsageError("Usage: kampus files read <id> [--pages 3-5]")
            first, last = _parse_range(args.pages)
            _out(queries.read_pages(conn, args.ids[0], first, last), as_json, render_read)
        else:
            targets = [{"id": i} for i in args.ids] if args.ids else (
                queries.files(conn, ids, args.name) if (args.course or args.name) else [])
            if not targets:
                raise UsageError("Usage: kampus files download <id>...  or  kampus files download --course X --name Y")
            results = download(campus, [f["id"] for f in targets])
            _out(results, as_json, render_downloads)
            return 0 if all(r.get("local_path") for r in results) else 1
    return 0


def mirror_root(cfg) -> Path:
    configured = (cfg.raw.get("material") or {}).get("mirror_dir")
    if configured:
        return Path(os.path.expanduser(str(configured)))
    documents = Path.home() / "Documents"
    return (documents if documents.is_dir() else Path.home()) / "kampus"


def mirror_command(args, campus: Campus, ids: list[int] | None) -> int:
    file_ids = set(args.ids) if args.ids else None
    if args.weeks:
        try:
            first, last = _parse_range(args.weeks)
        except ValueError:
            raise UsageError("--weeks takes a week or a range, like 3 or 1-6.") from None
        try:
            found = week.material(campus.conn, campus.now(), campus.cfg.tz, ids, first, last)
        except week.WeekError as exc:
            raise UsageError(str(exc)) from None
        file_ids = (file_ids or set()) | {f["file_id"] for c in found for w in c["weeks"] for f in w["files"]}
    if args.name:
        named = {f["id"] for f in queries.files(campus.conn, ids, args.name)}
        file_ids = named if file_ids is None else file_ids & named
    root = Path(os.path.expanduser(args.to)) if args.to else mirror_root(campus.cfg)
    data = mirror.mirror(campus, ids, file_ids, root, dry_run=args.dry_run)
    _out(data, getattr(args, "json", False), render_mirror)
    return 1 if data["skipped"] and not (data["copied"] or data["updated"] or data["already"]) else 0


def render_mirror(d) -> str:
    verb = "Would copy" if d["dry_run"] else "Copied"
    lines = []
    for s in d["copied"]:
        lines.append(f"  + {Path(s['target']).relative_to(d['to'])}")
    for s in d["updated"]:
        lines.append(f"  ↻ {Path(s['target']).relative_to(d['to'])} (changed on the LMS; your "
                     "earlier copy stays)")
    for s in d["skipped"]:
        lines.append(f"  ✗ {s['file']}: {s['reason']}")
    for s in d["not_ours"]:
        lines.append(f"  · {Path(s['target']).relative_to(d['to'])} is already there and isn't kampus's copy: "
                     "left alone")
    head = (f"{verb} {len(d['copied'])} new file(s)" + (f" and {len(d['updated'])} updated" if d["updated"] else "")
            + f" into {d['to']}" + (f"; {d['already']} already there." if d["already"] else "."))
    if not (d["copied"] or d["updated"] or d["skipped"] or d["not_ours"]):
        head = f"Nothing new: {d['already']} file(s) already in {d['to']}." if d["already"] else "No files to mirror."
    return "\n".join([head, *lines])


def week_command(args, campus: Campus, ids: list[int] | None) -> int:
    conn, now, tz = campus.conn, campus.now(), campus.cfg.tz
    exam = None
    first = last = args.week
    if args.weeks:
        try:
            first, last = _parse_range(args.weeks)
        except ValueError:
            first = None
        if first is None or last is None or first > last:
            raise UsageError("--weeks takes a range like 1-6.")
    try:
        if args.exam:
            exam = week.exam_weeks(conn, now, tz, _one_course(ids, "--exam"), campus.cfg.lms)
            first, last = exam["weeks"]
        data = week.material(conn, now, tz, ids, first, last)
    except week.WeekError as exc:
        raise UsageError(str(exc)) from None
    if exam:
        data = {**exam, "courses": data}
    _out(data, getattr(args, "json", False), lambda d: render_week(d, campus))
    return 0


def plan_command(args, campus: Campus) -> int:
    cfg = campus.cfg
    data = plan.build(campus.conn, campus.now(), cfg.tz, cfg.lms, cfg.passing_grade)
    page = plan.write(cfg.data_dir, data, cfg.tz, cfg.university)
    data["path"] = str(page)
    if args.open:
        opener = "open" if sys.platform == "darwin" else "xdg-open"
        try:
            subprocess.Popen([opener, str(page)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError:
            print(f"⚠ Couldn't open a browser: open {page} yourself.", file=sys.stderr)
    _out(data, getattr(args, "json", False), lambda d: render_plan(d, campus))
    return 0


def _id_list(found: list[dict]) -> str:
    return "\n".join(f"  {f['id']}  {f['course']}: {f['assignment']}" for f in found)


def done_command(args, campus: Campus, ids: list[int] | None) -> int:
    conn, now, words = campus.conn, campus.now(), " ".join(args.assignment)
    marked = queries.marked_done(conn)
    if words.isdigit():
        found = [queries.assignment(conn, now, int(words), ids)]
    else:
        found = queries.find_assignments(conn, now, words, ids)
        if not found:
            raise queries.NotFound(f"No assignment matches «{words}». `kampus assignments` lists them with their id.")
        if found[0]["matched_in"] != "title":  # only some instructions mention it: too loose to mark on its own
            raise UsageError(f"No assignment's title has «{words}», only the instructions of these. If you meant one, "
                             "run `kampus done <id>`:\n" + _id_list(found))
        found = [f for f in found if f["match_score"] == found[0]["match_score"]]
    fits = [f for f in found if (f["id"] in marked if args.undo else not f["submitted"])]
    if len(fits) > 1:
        raise UsageError("Several assignments match; run `kampus done <id>` with one of these ids:\n" + _id_list(fits))
    if not fits:
        a = found[0]
        raise UsageError(f"«{a['assignment']}» wasn't marked as handed in with `kampus done`." if args.undo else
                         f"«{a['assignment']}» is already handed in" + (" (you marked it)." if a["id"] in marked
                                                                       else ", the LMS says so."))
    a = fits[0]
    store.set_marked_submitted(conn, a["id"], not args.undo, timefmt.iso(now))
    page = campus.refresh_plan()
    data = {"id": a["id"], "assignment": a["assignment"], "course": a["course"], "done": not args.undo,
            "plan_updated": page is not None}
    _out(data, getattr(args, "json", False), lambda d: (
        f"↩ «{d['assignment']}» ({d['course']}) is pending again." if args.undo else
        f"✓ «{d['assignment']}» ({d['course']}) marked as handed in: it leaves your pending list, the radar and "
        f"the plan. Only this computer knows; `kampus done {d['id']} --undo` puts it back."))
    return 0


def brief_schedule(args) -> int:
    as_json = getattr(args, "json", False)
    if args.uninstall:
        message = schedule.uninstall(schedule.BRIEF)
    else:
        try:
            at = schedule.parse_time(args.at)
        except ValueError as exc:
            raise UsageError(str(exc)) from None
        message = schedule.install(schedule.BRIEF, at)
    _out({"schedule": schedule.installed(schedule.BRIEF)}, as_json, lambda d: message)
    return 1 if message.startswith("⚠") else 0


def _one_course(ids: list[int] | None, what: str) -> int:
    if not ids or len(ids) != 1:
        raise UsageError(f"{what} is for one course: add `--course` with words only that course's name has.")
    return ids[0]


def standing(args, campus: Campus, ids: list[int] | None) -> int:
    as_json = getattr(args, "json", False)
    conn = campus.conn
    if args.find_scheme:
        _out(grading.scheme_candidates(conn, ids), as_json, render_scheme_candidates)
        return 0
    if args.clear_scheme:
        cleared = grading.clear_scheme(conn, _one_course(ids, "--clear-scheme"))
        _out({"cleared": cleared}, as_json, lambda d: "Forgot the saved scheme." if cleared else "No scheme was saved.")
        return 0
    if args.scheme:
        course = _one_course(ids, "--scheme")
        try:
            raw = json.loads(sys.stdin.read() if args.scheme == "-" else open(args.scheme, encoding="utf-8").read())
        except (OSError, ValueError) as exc:
            raise UsageError(f"Couldn't read the scheme: {exc}") from None
        try:
            grading.save_scheme(conn, course, raw, timefmt.iso(campus.now()))
        except grading.SchemeError as exc:
            raise UsageError(str(exc)) from None
    _out(grading.standing(conn, ids, campus.cfg.lms, passing=campus.cfg.passing_grade, target=args.target), as_json,
         render_standing)
    return 0


def attendance_command(args, campus: Campus, ids: list[int] | None) -> int:
    as_json = getattr(args, "json", False)
    minimum = 100 - args.max_absent if args.max_absent is not None else args.min_percent
    changes_asked = any(v is not None for v in (args.total, minimum, args.absent, args.held, args.unrecorded,
                                                args.source)) or args.missed
    if args.clear:
        cleared = attendance.clear(campus.conn, _one_course(ids, "--clear"))
        _out({"cleared": cleared}, as_json, lambda d: "Forgot that course's count." if cleared else "There was none.")
        return 0
    if changes_asked:
        try:
            attendance.record(campus.conn, _one_course(ids, "Counting classes"), timefmt.iso(campus.now()),
                              total=args.total, min_percent=minimum, absent=args.absent, held=args.held,
                              unrecorded=args.unrecorded, missed=args.missed, source=args.source)
        except attendance.AttendanceError as exc:
            raise UsageError(str(exc)) from None
    _out(attendance.overview(campus.conn, ids), as_json, render_attendance)
    return 0


def download(campus: Campus, file_ids: list[int]) -> list[dict]:
    results = []
    for file_id in file_ids:
        try:
            f = queries.file_by_id(campus.conn, file_id)
        except queries.NotFound as exc:  # an unknown id does not stop the others
            results.append({"id": file_id, "file": str(file_id), "local_path": None, "error": str(exc)})
            continue
        try:
            path = campus.download(file_id)
            results.append({**queries.file_by_id(campus.conn, file_id), "local_path": str(path)})
        except CanvasError as exc:
            results.append({**f, "local_path": None, "error": str(exc)})
    return results


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    # a retry or a hidden course is not the student's business; the MCP server keeps them on stderr
    logging.basicConfig(level=logging.WARNING if args.cmd == "mcp" else logging.ERROR, format="%(message)s")
    if args.cmd == "mcp":
        from kampus import tools
        if not args.http and (args.new_secret or args.host != "127.0.0.1" or args.port != 8765):
            print("Error: --host, --port and --new-secret go with --http.", file=sys.stderr)
            return 1
        try:
            return tools.serve(args.http, args.host, args.port, args.new_secret)
        except ConfigError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            return 1
    if args.cmd == "skill":
        sys.stdout.write(resources.files("kampus").joinpath("SKILL.md").read_text(encoding="utf-8"))
        return 0
    campus = None
    try:
        if args.cmd in ("login", "logout", "status", "renew"):
            return account(args)
        campus = Campus(explicit=True)
        _keep_alive(campus.cfg)
        return run(args, campus)
    except (ConfigError, CanvasError, queries.NotFound, UsageError, renewal.RenewalError) as exc:
        if getattr(args, "json", False):  # an agent parses stdout: the error comes as JSON too
            _out({"error": str(exc)}, True, None)
        else:
            print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if campus is not None:
            campus.close()


if __name__ == "__main__":
    raise SystemExit(main())

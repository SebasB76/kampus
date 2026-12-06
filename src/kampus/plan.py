"""The week's plan: one thing that must get done each day, as a page the student keeps open.

From what is due (planner.due_items), each piece of work becomes a task with a first day it can be worked on:

  - an item worth HEAVY points of the final grade or more starts two days before it is due, the rest one day before
    (overdue work starts today)
  - work due before noon must be done the day before: nobody finishes it at 07:00 on the day
  - an exam (in person, or a calendar event that reads like one) gets a review task on each of the two days before,
    and is the must-do of its own day

Then day by day, among the tasks that can be worked on that day (started, and not past their deadline), the one
with the nearest deadline is that day's must-do: an exam, then handing something in (overdue work first), then
reviewing, then the heavier first. Work started early comes back on its deadline to be finished, and a task never lands after its
deadline; whatever else is due that day is listed under the must-do, so nothing is hidden.

`write()` saves the page at <data_dir>/plan.html. Once that file exists, every sync rewrites it (core.Campus), and so
does `kampus done`, so the page follows what is handed in. Every text from the LMS is escaped, and only http(s)
links become links. The page runs no script; the only thing it loads is its two fonts from Google Fonts (nothing
about the student goes with that request), and it falls back to the system's fonts offline. Its look is the
«explainer» one: dark, Google Sans Flex and Google Sans Code, soft panels, a heading that says the point, and the
week's load drawn to scale.
"""

from __future__ import annotations

import html
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from kampus import planner, queries, timefmt

HEAVY = 10        # points of the final 100 from which work starts two days ahead
REVIEW_DAYS = 2   # review days before an exam
EARLY = 12        # work due before this hour is done the day before
EXAMS = ("exam", "in_person")
RANK = {"exam": 0, "work": 1, "review": 2}  # on a shared deadline: sit the exam, hand work in, then review
FILE = "plan.html"


def path(data_dir: Path) -> Path:
    return data_dir / FILE


def _day(value: str, tz: ZoneInfo) -> date:
    return timefmt.parse(value).astimezone(tz).date()


def _tasks(items: list[dict], today: date, tz: ZoneInfo) -> list[dict]:
    tasks = []
    for i in items:
        due = _day(i["due"], tz)
        if i["kind"] in EXAMS:
            tasks.append({"kind": "exam", "item": i, "start": due, "deadline": due})
            for back in range(REVIEW_DAYS, 0, -1):
                day = due - timedelta(days=back)
                if day >= today:
                    tasks.append({"kind": "review", "item": i, "start": day, "deadline": day})
        elif i["kind"] != "event":
            lead = 0 if i["late"] else 2 if (i["weight"] or 0) >= HEAVY else 1
            early = timefmt.parse(i["due"]).astimezone(tz).hour < EARLY
            deadline = today if i["late"] else max(today, due - timedelta(days=1)) if early else due
            tasks.append({"kind": "work", "item": i, "start": min(deadline, max(today, due - timedelta(days=lead))),
                          "deadline": deadline})
    return tasks


def _action(task: dict, day: date, tz: ZoneInfo) -> str:
    i = task["item"]
    due = _day(i["due"], tz)
    if task["kind"] == "exam":
        return f"Sit {i['title']} at {timefmt.parse(i['due']).astimezone(tz):%H:%M}"
    if task["kind"] == "review":
        left = (due - day).days
        return f"Review for {i['title']} ({'tomorrow' if left == 1 else f'in {left} days'})"
    if i["late"]:
        return f"Hand in {i['title']} (overdue)"
    if due == day:
        return f"Finish and hand in {i['title']}"
    return f"Work on {i['title']} (due {timefmt.human(i['due'], tz)})"


def build(conn: sqlite3.Connection, now: datetime, tz: ZoneInfo, lms: str, passing: float | None,
          ids: list[int] | None = None, days: int = 7) -> dict:
    today = now.astimezone(tz).date()
    # work due a little after the window can start inside it
    items = planner.due_items(conn, now, ids, days + REVIEW_DAYS, lms)
    tasks = _tasks(items, today, tz)
    status = planner.status(conn, now, tz, [i for i in items if _day(i["due"], tz) < today + timedelta(days=days)],
                            planner.clashes(items), lms, passing)
    plan = []
    for offset in range(days):
        day = today + timedelta(days=offset)
        ready = [t for t in tasks if not t.get("taken") and t["start"] <= day <= t["deadline"]]
        must = min(ready, key=lambda t: (t["deadline"], RANK[t["kind"]], not t["item"]["late"],
                                         -(t["item"]["weight"] or 0), t["item"]["due"]), default=None)
        if must:
            must["taken"] = True
            if must["kind"] == "work" and day < must["deadline"]:  # started early: finished on its day
                tasks.append({**must, "start": must["deadline"], "taken": False})
            i = must["item"]
            must = {"action": _action(must, day, tz), "kind": must["kind"], "id": i["id"], "item_kind": i["kind"],
                    "title": i["title"], "course": i["course"], "due": i["due"], "weight": i["weight"],
                    "late": i["late"], "delivery": i["delivery"], "url": i["url"],
                    "first_step": planner.first_step(conn, now, i) if must["kind"] == "work" else None}
        due = [i for i in items if (_day(i["due"], tz) == day and not i["late"]) or (i["late"] and offset == 0)]
        plan.append({"date": day.isoformat(), "weekday": day.strftime("%A"), "must_do": must, "due": due})
    return {"generated_at": timefmt.iso(now), "status": status, "days": plan,
            "later": [t["item"] for t in tasks if not t.get("taken") and t["kind"] == "work"
                      and _day(t["item"]["due"], tz) >= today + timedelta(days=days)]}


def write(data_dir: Path, plan: dict, tz: ZoneInfo, university: str) -> Path:
    target = path(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(".tmp")
    tmp.write_text(render(plan, tz, university), encoding="utf-8")
    tmp.replace(target)  # a browser reloading it never sees half a page
    return target


def refresh(data_dir: Path, build_plan) -> Path | None:
    """Rewrite the page if the student has one; `build_plan()` returns (plan, tz, university)."""
    if not path(data_dir).exists():
        return None
    plan, tz, university = build_plan()
    return write(data_dir, plan, tz, university)


# -- the page ---------------------------------------------------------------------------------------

FONTS = ('<link rel="preconnect" href="https://fonts.googleapis.com">'
         '<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>'
         '<link href="https://fonts.googleapis.com/css2?family=Google+Sans+Flex:wght@400;500;600'
         '&family=Google+Sans+Code:wght@400;500&display=swap" rel="stylesheet">')
KIND_LABEL = {"quiz": "quiz", "in_person": "exam", "exam": "exam", "event": "event", "peer_review": "peer review",
              "assignment": "assignment"}
STATE_HEAD = {"on_track": "On track", "overloaded": "Overloaded", "behind": "Behind", "stuck": "At risk"}


def _link(url: str | None, text: str) -> str:
    text = html.escape(text)
    if url and url.startswith(("https://", "http://")):
        return f'<a href="{html.escape(url, quote=True)}" rel="noreferrer">{text}</a>'
    return text


def _code(text: str) -> str:
    """Escaped, with `backticked` spans as code."""
    return re.sub(r"`([^`]+)`", r"<code>\1</code>", html.escape(text))


def _when(value: str, tz: ZoneInfo) -> str:
    return timefmt.parse(value).astimezone(tz).strftime("%H:%M")


def _pts(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _color(i: dict) -> str:
    if i.get("late"):
        return "late"
    return "exam" if i.get("item_kind", i.get("kind")) in EXAMS else "work"


STYLE = """
:root{--bg:#000;--panel:#111;--fg:#f5f5f5;--muted:color-mix(in srgb,var(--fg) 70%,var(--bg));--faint:#818181;
--line:#191919;--line-strong:color-mix(in srgb,var(--fg) 16%,var(--bg));--work:#346bf1;--exam:#f5a524;--late:#f2555a;
--ok:#3ccf8e;--soft:color-mix(in srgb,var(--work) 16%,var(--bg));
--sans:"Google Sans Flex","Google Sans",ui-sans-serif,system-ui,sans-serif;
--mono:"Google Sans Code",ui-monospace,"SF Mono",Menlo,monospace;color-scheme:dark}
*{box-sizing:border-box;min-width:0}
body{margin:0;background:var(--bg);color:var(--fg);font:16px/1.65 var(--sans);-webkit-font-smoothing:antialiased}
main{max-width:980px;margin:0 auto;padding:48px max(5vw,16px) 64px}
h1,h2{font-weight:500;line-height:1.05;letter-spacing:-.04em;margin:0}
h1{font-size:clamp(32px,5vw,48px);max-width:22ch;margin:14px 0 12px}
h2{font-size:24px;margin:56px 0 16px}
a{color:inherit;text-decoration-color:var(--line-strong);text-underline-offset:3px}
a:hover{text-decoration-color:currentColor}
code{font-family:var(--mono);font-size:.88em;background:var(--panel);border:1px solid var(--line);border-radius:6px;
padding:1px 6px;overflow-wrap:anywhere}
.mono{font-family:var(--mono)}
.top{display:flex;flex-wrap:wrap;align-items:center;gap:10px;color:var(--faint);font-size:14px}
.pill{display:inline-block;font:500 12px/1 var(--mono);padding:6px 10px;border-radius:99px;border:1px solid var(--line-strong);
color:var(--muted)}
.pill.on_track{color:var(--ok);border-color:color-mix(in srgb,var(--ok) 45%,var(--bg))}
.pill.overloaded{color:var(--exam);border-color:color-mix(in srgb,var(--exam) 45%,var(--bg))}
.pill.behind,.pill.stuck{color:var(--late);border-color:color-mix(in srgb,var(--late) 45%,var(--bg))}
.lede{color:var(--muted);max-width:62ch;margin:0}
.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px;margin-top:36px}
.stat{background:var(--panel);border-radius:16px;padding:18px 20px}
.stat b{display:block;font:500 40px/1 var(--mono);letter-spacing:-.03em}
.stat span{color:var(--faint);font-size:14px}
.panel{background:var(--panel);border-radius:16px;padding:22px 24px}
.load{display:grid;grid-template-columns:max-content minmax(0,1fr) max-content;gap:12px 16px;align-items:center}
.load .d{font:500 14px var(--mono);color:var(--muted)}.load .d.today{color:var(--fg)}
.track{display:flex;gap:4px;height:14px}
.seg{height:14px;border-radius:99px;background:var(--work)}
.seg.exam{background:var(--exam)}.seg.late{background:var(--late)}
.seg.unknown{background:transparent;border:2px dashed var(--line-strong)}
.load .v{font:14px var(--mono);color:var(--muted);text-align:right;white-space:nowrap}
.caption{color:var(--faint);font-size:14px;margin:14px 0 0}
.legend{display:flex;flex-wrap:wrap;gap:16px;color:var(--faint);font-size:13px;margin-top:10px}
.legend i{display:inline-block;width:18px;height:8px;border-radius:99px;margin-right:6px;vertical-align:middle}
.days{display:grid;gap:10px}
.day{display:grid;grid-template-columns:120px minmax(0,1fr);gap:20px;background:var(--panel);border-radius:16px;
padding:20px 24px}
.day.today{box-shadow:inset 0 0 0 1px color-mix(in srgb,var(--work) 55%,var(--bg))}
.day .when{font:500 14px/1.4 var(--mono);color:var(--faint)}.day .when b{display:block;color:var(--fg);font-weight:500;
font-size:15px}
.day.today .when b{color:var(--work)}
.must{font-size:20px;line-height:1.3;letter-spacing:-.01em;font-weight:500;margin:0}
.must .tag{margin-left:8px;vertical-align:3px}
.tag{display:inline-block;font:500 11px/1 var(--mono);padding:4px 8px;border-radius:99px;background:var(--soft);
color:var(--muted)}
.tag.exam{background:color-mix(in srgb,var(--exam) 18%,var(--bg))}.tag.late{background:color-mix(in srgb,var(--late) 20%,var(--bg))}
.course{color:var(--faint);font-size:14px;margin:4px 0 0}
.step{color:var(--muted);font-size:15px;margin:12px 0 0;overflow-wrap:anywhere}
.also{list-style:none;margin:16px 0 0;padding:12px 0 0;border-top:1px solid var(--line)}
.also li{display:grid;grid-template-columns:minmax(0,1fr) max-content;gap:12px;font-size:15px;padding:4px 0}
.also .t{font-family:var(--mono);font-size:13px;color:var(--faint);text-align:right}
.free{color:var(--faint);margin:0}
.day.empty{padding-block:14px}
.later{color:var(--muted);margin:0}
.rule{font-size:22px;line-height:1.3;letter-spacing:-.02em;font-weight:500;margin:56px 0 8px;max-width:40ch}
.small{color:var(--faint);font-size:13px;max-width:72ch;margin:0}
@media (max-width:640px){.day{grid-template-columns:1fr;gap:10px}.day .when b{display:inline;margin-right:8px}
.load{grid-template-columns:max-content minmax(0,1fr)}.load .v{grid-column:2;text-align:left;margin-top:-8px}
.load .v.none{display:none}}
"""


def _headline(plan: dict) -> str:
    """The point of the week as one sentence: the thing to do today."""
    s, first = plan["status"], plan["days"][0]["must_do"]
    if s["state"] == "stuck":
        return s["action"]
    if first:
        return f"{first['action']} today."
    busy = next((d for d in plan["days"] if d["must_do"]), None)
    if busy:
        return f"Nothing is due today. Next up: {busy['must_do']['title']}, {busy['weekday']}."
    return "Nothing is due this week: a good one to get ahead."


def _lede(plan: dict) -> str:
    """Why, and what comes after today."""
    s = plan["status"]
    text = f"{STATE_HEAD[s['state']]}: {s['reason']}."
    if s["state"] == "stuck":
        return text
    after = [f"{d['must_do']['action']} on {d['weekday']}" for d in plan["days"][1:] if d["must_do"]][:2]
    return text + (f" After today: {'; '.join(after)}." if after else "")


def _load(plan: dict, tz: ZoneInfo) -> str:
    days = []
    for n, d in enumerate(plan["days"]):
        items = d["due"]
        known = sum(i["weight"] or 0 for i in items)
        days.append((n, d, items, known))
    top = max([k for *_, k in days] + [1])
    rows = []
    for n, d, items, known in days:
        day = date.fromisoformat(d["date"])
        segs = "".join(
            f'<span class="seg {_color(i)}" style="flex:0 0 {max(1.5, (i["weight"] or 0) / top * 100):.2f}%" '
            f'title="{html.escape(i["title"], quote=True)}"></span>' if i["weight"] else
            f'<span class="seg unknown" style="flex:0 0 3%" title="{html.escape(i["title"], quote=True)}"></span>'
            for i in sorted(items, key=lambda i: -(i["weight"] or 0)))
        value = (f"up to {_pts(known)} pts · {len(items)} due" if known else f"{len(items)} due") if items else "—"
        rows.append(f'<div class="d{" today" if n == 0 else ""}">{d["weekday"][:3]} {day.day}</div>'
                    f'<div class="track">{segs}</div><div class="v{"" if items else " none"}">{value}</div>')
    return f'<div class="panel"><div class="load">{"".join(rows)}</div></div>'


def _day_card(d: dict, n: int, tz: ZoneInfo) -> str:
    day = date.fromisoformat(d["date"])
    label = "Today" if n == 0 else "Tomorrow" if n == 1 else d["weekday"]
    when = f'<div class="when"><b>{label}</b>{day.day} {timefmt.MONTHS[day.month - 1]}</div>'
    m = d["must_do"]
    others = [i for i in d["due"] if not (m and i["id"] == m["id"] and i["kind"] == m["item_kind"])]
    if not m and not others:
        return (f'<section class="day empty{" today" if n == 0 else ""}">{when}'
                '<p class="free">Nothing must get done: get ahead on reading.</p></section>')
    body = ""
    if m:
        tag = KIND_LABEL.get(m["item_kind"], "") if m["kind"] != "review" else "review"
        tags = f'<span class="tag {_color(m)}">{html.escape(tag)}</span>' if tag and tag != "assignment" else ""
        if m["weight"]:
            tags += f'<span class="tag">up to {_pts(m["weight"])} pts</span>'
        body += f'<p class="must">{_link(m["url"], m["action"])}{tags}</p>'
        body += f'<p class="course">{html.escape(m["course"] or "")}</p>'
        if m["first_step"]:
            body += f'<p class="step">First step: {_code(m["first_step"])}</p>'
        if m["kind"] == "work" and m["item_kind"] == "assignment" and m["delivery"] != queries.CANVAS_SUBMISSION:
            body += f'<p class="step">Handed it in outside the LMS? <code>kampus done {m["id"]}</code></p>'
    else:
        body += '<p class="free">Nothing must get done.</p>'
    if others:
        body += '<ul class="also">' + "".join(
            f'<li><span>{_link(i["url"], i["title"])} <span class="course">· {html.escape(i["course"] or "")}'
            f'</span></span><span class="t">{"overdue" if i["late"] else _when(i["due"], tz)}</span></li>'
            for i in others) + "</ul>"
    return f'<section class="day{" today" if n == 0 else ""}">{when}<div>{body}</div></section>'


def render(plan: dict, tz: ZoneInfo, university: str) -> str:
    s = plan["status"]
    items = [i for d in plan["days"] for i in d["due"]]
    stats = [(sum(1 for i in items if not i["late"]), "due this week"),
             (sum(1 for i in items if i["late"]), "overdue"),
             (sum(1 for i in items if i["kind"] in EXAMS), "exams"),
             (sum(1 for d in plan["days"] if not d["must_do"]), "free days")]
    later = ""
    if plan["later"]:
        later = ('<h2>Coming right after</h2><p class="later">' + "; ".join(
            f'{_link(i["url"], i["title"])} <span class="mono">({html.escape(timefmt.human(i["due"], tz))})</span>'
            for i in plan["later"]) + "</p>")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Your week · kampus</title>{FONTS}<style>{STYLE}</style></head>
<body><main>
<div class="top"><span class="pill {html.escape(s['state'])}">{html.escape(STATE_HEAD[s['state']])}</span>
<span>{html.escape(university)} · updated <span class="mono">{html.escape(timefmt.human(plan['generated_at'], tz))}</span></span></div>
<h1>{html.escape(_headline(plan))}</h1>
<p class="lede">{html.escape(_lede(plan))}</p>
<div class="stats">{''.join(f'<div class="stat"><b>{v}</b><span>{label}</span></div>' for v, label in stats)}</div>
<h2>Where the week's weight falls</h2>
{_load(plan, tz)}
<div class="legend"><span><i style="background:var(--work)"></i>work to hand in</span>
<span><i style="background:var(--exam)"></i>exam</span><span><i style="background:var(--late)"></i>overdue</span>
<span><i style="border:2px dashed var(--line-strong)"></i>weight unknown</span></div>
<p class="caption">Each segment is one thing due, as long as the points of its course's final grade it can be worth;
the heaviest day runs full width.</p>
<h2>One thing a day</h2>
<div class="days">{''.join(_day_card(d, n, tz) for n, d in enumerate(plan['days']))}</div>
{later}
<p class="rule">Heavy work starts two days early, exams get review days, and nothing lands after its deadline.</p>
<p class="small">Weights are upper bounds: when a course adds work to a group, each piece of it weighs less. This
page rewrites itself on every sync; <code>kampus done &lt;id&gt;</code> takes off what you handed in outside the
LMS.</p>
</main></body></html>
"""

"""What changed in the student's courses: the `events` each sync records, read back.

A sync appends an event for every change it notices (a new assignment, a due date moved, a grade posted, an
announcement, a file); the first read of each course stays silent, so nothing here is history the student never
saw happen. `kampus changes` shows the events since the last time the student asked, and remembers the newest one
shown (its `mark`): asking again right away answers «nothing new». A window in days, or one course, is a look
that does not move that mark. The morning brief keeps a mark of its own, so a brief that went out does not use up
what `kampus changes` would show, and the other way round.
"""

from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta

from kampus import timefmt
from kampus.store import get_meta, set_meta

FIRST_LOOK = timedelta(days=7)   # what a first `kampus changes` goes back over

LABEL = {
    "new_course": "new course",
    "new_assignment": "new assignment",
    "due_changed": "due date moved",
    "grade_posted": "grade posted",
    "grade_changed": "grade changed",
    "comment_posted": "new comment on your work",
    "new_announcement": "new announcement",
    "new_file": "new file",
    "file_updated": "file updated",
    "new_link": "new link",
    "new_discussion": "new forum topic",
    "discussion_reply": "reply to your post",
    "new_event": "new calendar event",
    "event_changed": "calendar event moved",
    "new_message": "new message",
    "new_notification": "new notification",
    "new_group": "new group",
    "peer_review_assigned": "peer review to do",
}
# The field of each kind's payload that names the thing that changed.
TITLE_FIELDS = ("assignment", "title", "file", "link", "subject", "group")


def _row(r: sqlite3.Row) -> dict:
    payload = json.loads(r["payload"])
    title = next((payload[k] for k in TITLE_FIELDS if payload.get(k)), None) or payload.get("course")
    return {"id": r["id"], "kind": r["kind"], "label": LABEL.get(r["kind"], r["kind"].replace("_", " ")),
            "at": r["created_at"], "course": payload.pop("course", None) or r["course_name"],
            "course_id": r["course_id"], "title": title, **payload}


def changes(conn: sqlite3.Connection, now: datetime, ids: list[int] | None = None, *,
            days: float | None = None, after_id: int | None = None) -> list[dict]:
    """Events oldest first: those newer than `after_id`, or recorded in the last `days`."""
    where, params = [], []
    if after_id is not None:
        where.append("e.id > ?")
        params.append(after_id)
    if days is not None:
        where.append("e.created_at >= ?")
        params.append(timefmt.iso(now - timedelta(days=days)))
    if ids is not None:
        where.append(f"e.course_id IN ({','.join('?' * len(ids))})")
        params.extend(ids)
    rows = conn.execute(
        f"""SELECT e.*, c.name AS course_name FROM events e LEFT JOIN courses c ON c.id = e.course_id
            WHERE {' AND '.join(where) or '1 = 1'} ORDER BY e.id""", params).fetchall()
    return [_row(r) for r in rows]


def since_last_look(conn: sqlite3.Connection, now: datetime, ids: list[int] | None = None, *,
                    days: float | None = None, peek: bool = False, mark: str = "changes",
                    first_look: timedelta = FIRST_LOOK) -> dict:
    """What `kampus changes` answers. Without `days` or a course, the events since the last time it was asked
    (a first time: `first_look`), and that look is remembered unless `peek`. The meta keys `<mark>_seen_event`
    (the newest event shown) and `<mark>_seen_at` (when) hold it."""
    seen_key, seen_at = f"{mark}_seen_event", f"{mark}_seen_at"
    seen = get_meta(conn, seen_key)
    moves_mark = not peek and days is None and ids is None
    remembered = days is None and seen is not None
    if days is None and seen is None:
        days = first_look.total_seconds() / 86400
    found = changes(conn, now, ids, days=days, after_id=int(seen) if remembered else None)
    since = get_meta(conn, seen_at) if remembered else timefmt.iso(now - timedelta(days=days))
    if moves_mark:
        set_meta(conn, seen_key, str(conn.execute("SELECT COALESCE(MAX(id), 0) FROM events").fetchone()[0]))
        set_meta(conn, seen_at, timefmt.iso(now))
        conn.commit()
    return {"since": since, "since_last_look": remembered, "changes": found}

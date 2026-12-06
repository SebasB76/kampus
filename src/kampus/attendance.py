"""How many more classes the student can miss, from what they tell kampus.

Neither LMS tells a student their absences through what kampus reads: Canvas has no attendance in its API for
students, and Moodle's Attendance plugin offers no read function in the app's service. So the student keeps the
count here (`kampus attendance --course X --total 32 --min 70 --absent 6`) and kampus does the arithmetic, the
way matheussilvano/moodle-mcp does it: the classes one must attend are the minimum share of the total rounded up,
the rest can be missed, and classes already held but not on record yet (`unrecorded`: the student doesn't know how
they were marked) give a worst case beside the best one.
"""

from __future__ import annotations

import math
import sqlite3

FIELDS = ("total", "min_percent", "absent", "held", "unrecorded")


class AttendanceError(ValueError):
    pass


def record(conn: sqlite3.Connection, course_id: int, now: str, *, total: int | None = None,
           min_percent: float | None = None, absent: int | None = None, held: int | None = None,
           unrecorded: int | None = None, missed: int = 0, source: str | None = None) -> None:
    """Update what the student said about one course; what they leave out stays as it was."""
    row = conn.execute("SELECT * FROM attendance WHERE course_id = ?", (course_id,)).fetchone()
    current = {f: row[f] for f in FIELDS} if row else dict.fromkeys(FIELDS)
    given = {"total": total, "min_percent": min_percent, "absent": absent, "held": held, "unrecorded": unrecorded}
    current.update({k: v for k, v in given.items() if v is not None})
    if missed:
        current["absent"] = (current["absent"] or 0) + missed
        if current["held"] is not None:
            current["held"] += missed
    for key in ("total", "absent", "held", "unrecorded"):
        if current[key] is not None and current[key] < 0:
            raise AttendanceError(f"--{key} can't be negative.")
    if current["min_percent"] is not None and not 0 < current["min_percent"] <= 100:
        raise AttendanceError("The minimum attendance is a percent between 0 and 100.")
    if current["total"] is not None and current["held"] is not None and current["held"] > current["total"]:
        raise AttendanceError("More classes held than the course has: check --held and --total.")
    if current["held"] is not None and (current["absent"] or 0) + (current["unrecorded"] or 0) > current["held"]:
        raise AttendanceError("More absences (plus unrecorded classes) than classes held.")
    conn.execute(
        """INSERT INTO attendance(course_id, total, min_percent, absent, held, unrecorded, source, updated_at)
           VALUES (:course_id, :total, :min_percent, :absent, :held, :unrecorded, :source, :now)
           ON CONFLICT(course_id) DO UPDATE SET total = excluded.total, min_percent = excluded.min_percent,
             absent = excluded.absent, held = excluded.held, unrecorded = excluded.unrecorded,
             source = COALESCE(excluded.source, attendance.source), updated_at = excluded.updated_at""",
        {**current, "course_id": course_id, "source": source, "now": now})
    conn.commit()


def clear(conn: sqlite3.Connection, course_id: int) -> bool:
    cur = conn.execute("DELETE FROM attendance WHERE course_id = ?", (course_id,))
    conn.commit()
    return cur.rowcount == 1


def figures(row: sqlite3.Row | dict) -> dict:
    """The arithmetic for one course. `can_still_miss` is the best case (every class not on record counted as
    attended); `can_still_miss_worst` counts them as absences."""
    total, minimum = row["total"], row["min_percent"]
    absent, held, unrecorded = row["absent"] or 0, row["held"], row["unrecorded"] or 0
    out = {"total": total, "min_percent": minimum, "absent": absent, "held": held, "unrecorded": unrecorded,
           "source": row["source"], "updated_at": row["updated_at"]}
    if held:
        out["attendance_so_far"] = round((held - absent) / held * 100, 1)
    if total is None or minimum is None:
        missing = " and ".join(x for x, v in (("--total", total), ("--min", minimum)) if v is None)
        return {**out, "status": "incomplete", "note": f"Tell kampus {missing} to know how many you can miss."}
    must_attend = math.ceil(total * minimum / 100 - 1e-9)
    allowed = total - must_attend
    best, worst = allowed - absent, allowed - absent - unrecorded
    status = "over" if best < 0 else "at_limit" if best == 0 else "tight" if worst <= 1 else "ok"
    out.update({"must_attend": must_attend, "allowed_absences": allowed, "can_still_miss": max(best, 0),
                "can_still_miss_worst": max(worst, 0), "status": status})
    if held is not None:
        out["classes_left"] = total - held
    return out


def overview(conn: sqlite3.Connection, ids: list[int] | None) -> list[dict]:
    marks = f" AND c.id IN ({','.join('?' * len(ids))})" if ids is not None else ""
    rows = conn.execute(
        f"""SELECT a.*, c.name AS course_name FROM attendance a JOIN courses c ON c.id = a.course_id
            WHERE c.active = 1{marks} ORDER BY c.name""", ids or []).fetchall()
    return [{"course": r["course_name"], "course_id": r["course_id"], **figures(r)} for r in rows]

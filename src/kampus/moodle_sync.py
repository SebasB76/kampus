"""Reads a Moodle into the same store the Canvas sync fills, so every query, command and tool reads it alike.

How Moodle's things land in the store:

  courses        the student's visible courses that have not ended; the course total of the gradebook is the
                 current score, in the course's own scale (`current_grade` adds its maximum: «87/110»)
  assignments    Assignment activities (id: the course-module id, the one in the activity's address), quizzes
                 (also in `quizzes`, as Canvas's `online_quiz`), and every other gradebook column once it has a
                 grade (an exam the professor typed in, a graded forum), so `notas` shows them all
  announcements  the discussions of each course's «Avisos» forum (type `news`)
  discussions    the discussions of every other forum, the newest of each
  files          what Resource and Folder activities hold, what an assignment or an announcement attaches, and
                 the LMS files a text links to. Moodle gives a file an address and no id: `file_keys` numbers them
  links          URL activities and the outside links of those texts
  module_items   the course page in order: its sections are the «modules»
  calendar_events  events a professor put in a course's calendar (an activity's own deadline is its assignment)
  course_staff   the course contacts

  inbox_messages what the course contacts wrote to the student in Moodle's messaging (a classmate's never), under the
                 course when the author teaches only one of the student's courses, under none (0) otherwise
  notifications  what the site's bell shows: a grade, a forum post, a deadline

Not read: groups and peer reviews.

Moodle answers "whether I handed this in" one assignment at a time, so that is asked only while it can still
change: not for what the gradebook already shows graded, nor once the hand-in window closed a month ago.
"""

from __future__ import annotations

import html
import json
import re
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import unquote, urlsplit

from kampus import extras, timefmt
from kampus.canvas import CanvasError, InvalidTokenError, ThrottledError
from kampus.catalog import ANCHOR, HREF, IMAGE_NAME, html_to_text, mark_duplicates, refs, term_year
from kampus.queries import quiz_info
from kampus.store import get_meta, set_meta
from kampus.sync import ASKS_SCAN, HIDDEN, _Syncer

USER_ID = "moodle_user_id"
GRADE_ITEM_BASE = 10 ** 10  # ids of gradebook columns with no activity behind them, clear of course-module ids
SETTLED_AFTER = timedelta(days=30)
NEWS_PAGE = 50
FORUM_PAGE = 20
NEWEST_POST_FIRST, NEWEST_FIRST = 1, 3  # mod_forum's sort orders
SUBMISSION_TYPE = {"file": "online_upload", "onlinetext": "online_text_entry"}
ITEM_KIND = {"resource": "File", "folder": "Folder", "page": "Page", "assign": "Assignment", "quiz": "Quiz",
             "forum": "Discussion", "url": "ExternalUrl", "lti": "ExternalTool", "label": "Label"}
PLUGINFILE = re.compile(r"^(?P<root>.*?)/(?:webservice/)?pluginfile\.php(?P<path>/.+)$")


def stamp(seconds) -> str | None:
    return timefmt.iso(datetime.fromtimestamp(int(seconds), timezone.utc)) if seconds else None


def plain(value: str | None) -> str:
    """A name as a person reads it: Moodle sends them with HTML entities, sometimes with tags."""
    return re.sub(r"\s+", " ", html_to_text(value)).strip()


def user_id(conn, client) -> int:
    known = get_meta(conn, USER_ID)
    if known:
        return int(known)
    me = client.call("core_webservice_get_site_info")["userid"]
    set_meta(conn, USER_ID, str(me))
    return me


class MoodleSyncer(_Syncer):
    def __init__(self, *args):
        super().__init__(*args)
        self.url = self.cfg.url
        self.host = urlsplit(self.url).netloc
        self.me = user_id(self.conn, self.client)
        self.course_ids: list[int] = []
        self.batches: dict[str, object] = {}

    def steps(self) -> tuple:
        return (("assignments", "assignments", self.assignments),
                ("announcements", "announcements", self.announcements),
                ("files", "files", self.files),
                ("staff", "instructors", self.staff),
                ("discussions", "forums", self.discussions))

    def account(self, courses: list[dict]) -> None:
        extras.read_all(self, courses, (("calendar", lambda s, found, quiet: self.calendar(found, quiet)),
                                        ("inbox", lambda s, found, quiet: self.inbox(found, quiet)),
                                        ("notifications", lambda s, found, quiet: self.notifications(found, quiet))))

    def batch(self, function: str, params: dict):
        """One read that answers for every course. A failure is kept too, so each course reports it as its own."""
        if function not in self.batches:
            try:
                self.batches[function] = self.client.call(function, params)
            except (InvalidTokenError, ThrottledError):
                raise
            except CanvasError as exc:
                self.batches[function] = exc
        found = self.batches[function]
        if isinstance(found, CanvasError):
            raise found
        return found

    def file_id(self, key: str) -> int:
        self.conn.execute("INSERT OR IGNORE INTO file_keys(key) VALUES (?)", (key,))
        return self.conn.execute("SELECT id FROM file_keys WHERE key = ?", (key,)).fetchone()["id"]

    # -- courses ----------------------------------------------------------------------

    def courses(self) -> list[dict]:
        ended = self.now.timestamp()
        courses = []
        for c in self.client.call("core_enrol_get_users_courses", {"userid": self.me}):
            if not c.get("visible", 1) or c.get("hidden") or (c.get("enddate") and c["enddate"] < ended):
                continue
            courses.append({
                "id": c["id"],
                "name": plain(c.get("fullname")) or plain(c.get("shortname")) or f"Curso {c['id']}",
                "course_code": plain(c.get("shortname")) or None,
                "term": None,
                "html_url": f"{self.url}/course/view.php?id={c['id']}",
                "current_score": None,
                "current_grade": None,
                "term_start": stamp(c.get("startdate")),
                "term_end": stamp(c.get("enddate")),
                "weighted_groups": None,
            })
        self.course_ids = [c["id"] for c in courses]
        return courses

    def upsert_course(self, c: dict) -> bool:
        # The score comes later, from the gradebook: until it is read again, the saved one stands.
        saved = self.conn.execute("SELECT current_score, current_grade FROM courses WHERE id = ?", (c["id"],)).fetchone()
        return super().upsert_course({**c, **(dict(saved) if saved else {})})

    # -- assignments, quizzes and grades ------------------------------------------------

    def assignments(self, course: dict, quiet: bool) -> None:
        cid = course["id"]
        items = self._grade_items(course)
        by_activity = {(i.get("itemmodule"), i.get("iteminstance")): i for i in items
                       if i.get("itemtype") == "mod" and not i.get("itemnumber")}
        bodies = self.bodies.setdefault(cid, [])
        seen, stored = [], set()
        listed = self.batch("mod_assign_get_assignments", {"courseids": self.course_ids})
        for a in next((c.get("assignments") or [] for c in listed.get("courses") or [] if c.get("id") == cid), []):
            row = self._assign(course, a, by_activity.get(("assign", a["id"])), bodies)
            seen.append(row["id"])
            stored.add(("assign", a["id"]))
            self.store_assignment(course, row, quiet)
        quizzes = self.batch("mod_quiz_get_quizzes_by_courses", {"courseids": self.course_ids})
        for q in quizzes.get("quizzes") or []:
            if q.get("course") == cid:
                row = self._quiz_row(course, q, by_activity.get(("quiz", q["id"])))
                seen.append(row["id"])
                stored.add(("quiz", q["id"]))
                self.store_assignment(course, row, quiet, self._store_quiz(q))
        for item in items:
            if item.get("itemtype") in ("course", "category") or item.get("graderaw") is None:
                continue
            if not item.get("itemnumber") and (item.get("itemmodule"), item.get("iteminstance")) in stored:
                continue
            row = self._grade_only(course, item)
            seen.append(row["id"])
            self.store_assignment(course, row, quiet)
        self._deactivate("assignments", cid, seen)
        self.read.setdefault(cid, set()).add("assignments")

    def _grade_items(self, course: dict) -> list[dict]:
        """The student's row of the course gradebook; empty where the course hides it."""
        try:
            report = self.client.call("gradereport_user_get_grade_items", {"courseid": course["id"], "userid": self.me})
        except (InvalidTokenError, ThrottledError):
            raise
        except CanvasError as exc:
            if exc.status not in HIDDEN:
                raise
            return []
        items = next((u.get("gradeitems") or [] for u in report.get("usergrades") or []), [])
        total = next((i for i in items if i.get("itemtype") == "course"), None)
        graded = _graded(total)
        maximum = total.get("grademax") if total else None
        shown = graded["grade"] or (f"{graded['score']:g}/{maximum:g}" if graded["score"] is not None and maximum else None)
        self.conn.execute("UPDATE courses SET current_score = ?, current_grade = ? WHERE id = ?",
                          (graded["score"], shown, course["id"]))
        return items

    def _base_row(self, course: dict, activity_id: int, name: str, body: str | None) -> dict:
        found = refs(body, self.url)
        return {
            "id": activity_id, "course_id": course["id"], "name": name, "due_at": None, "lock_at": None,
            "html_url": None, "points_possible": None, "submission_types": "none", "allowed_extensions": "",
            "asks_scan": int(bool(ASKS_SCAN.search(f"{name} {body or ''}"))),
            "description": html_to_text(body) or None,
            "material": json.dumps({"files": [], "links": [url for url, _ in found.links]}, ensure_ascii=False),
            "rubric": None, "sub_state": None, "submitted_at": None, "score": None, "grade": None, "graded_at": None,
            "excused": 0, "missing": 0, "late": 0, "group_id": None, "points_deducted": None, "peer_reviews": 0,
            "stats": None, "feedback": "{}",
        }

    def _assign(self, course: dict, a: dict, item: dict | None, bodies: list) -> dict:
        name = plain(a.get("name")) or "(unnamed)"
        where = f"Assignment \"{name}\""
        attachments = a.get("introattachments") or []
        bodies.append((where, a.get("intro"), attachments))
        configs = {(c.get("plugin"), c.get("name")): c.get("value") for c in a.get("configs") or []
                   if c.get("subtype") == "assignsubmission"}
        types = [SUBMISSION_TYPE[p] for p in SUBMISSION_TYPE if configs.get((p, "enabled")) == "1"]
        row = self._base_row(course, a["cmid"], name, a.get("intro"))
        material = json.loads(row["material"])
        material["files"] = [self.file_id(key) for key, _ in self._attached(attachments, a.get("intro"))]
        prev = self.conn.execute("SELECT * FROM assignments WHERE id = ?", (a["cmid"],)).fetchone()
        row.update({
            "due_at": stamp(a.get("duedate")), "lock_at": stamp(a.get("cutoffdate")),
            "html_url": f"{self.url}/mod/assign/view.php?id={a['cmid']}",
            "points_possible": a["grade"] if (a.get("grade") or 0) > 0 else (item or {}).get("grademax"),
            "submission_types": ",".join(types) or "none",
            "allowed_extensions": ",".join(e.strip().lower().lstrip(".") for e in
                                           (configs.get(("file", "filetypeslist")) or "").split(",")
                                           if e.strip().startswith(".")),
            "material": json.dumps(material, ensure_ascii=False),
            **_graded(item),
        })
        if row["score"] is not None or row["grade"] is not None:
            row.update(sub_state="graded", submitted_at=prev["submitted_at"] if prev else None)
        elif a.get("nosubmissions"):
            pass
        elif self._settled(a.get("duedate"), a.get("cutoffdate"), prev):
            row.update({k: prev[k] for k in ("due_at", "sub_state", "submitted_at", "score", "grade", "graded_at",
                                             "feedback")})
        else:
            row.update(self._submission(a))
        return row

    def _settled(self, due, closes, prev) -> bool:
        """Read before, and its hand-in window closed long enough ago that the saved copy stands."""
        last = max(due or 0, closes or 0)
        return prev is not None and bool(last) and last < (self.now - SETTLED_AFTER).timestamp()

    def _submission(self, a: dict) -> dict:
        """Whether the student (or their team) handed this in, an extension they were given, and the grade where
        the gradebook is hidden but the assignment shows it."""
        try:
            status = self.client.call("mod_assign_get_submission_status", {"assignid": a["id"]})
        except (InvalidTokenError, ThrottledError):
            raise
        except CanvasError as exc:
            if exc.status not in HIDDEN:
                raise
            return {}
        last = status.get("lastattempt") or {}
        sub = last.get("teamsubmission") or last.get("submission") or {}
        found: dict = {}
        if last.get("extensionduedate"):
            found["due_at"] = stamp(last["extensionduedate"])
        if sub.get("status") == "submitted":
            found.update(sub_state="submitted", submitted_at=stamp(sub.get("timemodified")))
        grade = (status.get("feedback") or {}).get("grade") or {}
        try:
            score = float(grade.get("grade"))
        except (TypeError, ValueError):
            score = None
        if score is not None and score >= 0:
            shown = plain((status.get("feedback") or {}).get("gradefordisplay"))
            found.update(sub_state="graded", score=score, grade=None if _same_number(shown, score) else shown or None,
                         graded_at=stamp(grade.get("timemodified")))
        return found

    def _quiz_row(self, course: dict, q: dict, item: dict | None) -> dict:
        cmid = q["coursemodule"]
        name = plain(q.get("name")) or "(unnamed)"
        row = self._base_row(course, cmid, name, q.get("intro"))
        prev = self.conn.execute("SELECT * FROM assignments WHERE id = ?", (cmid,)).fetchone()
        row.update({
            "due_at": stamp(q.get("timeclose")), "lock_at": stamp(q.get("timeclose")),
            "html_url": f"{self.url}/mod/quiz/view.php?id={cmid}",
            "points_possible": q.get("grade") or (item or {}).get("grademax"),
            "submission_types": "online_quiz",
            **_graded(item),
        })
        if row["score"] is not None or row["grade"] is not None:
            row.update(sub_state="graded", submitted_at=prev["submitted_at"] if prev else None)
        elif self._settled(q.get("timeclose"), None, prev):
            row.update({k: prev[k] for k in ("sub_state", "submitted_at")})
        else:
            finished = self._attempts(q["id"])
            if finished:
                row.update(sub_state="submitted", submitted_at=stamp(max(finished)))
        return row

    def _attempts(self, quiz_id: int) -> list[int]:
        """When each finished attempt ended: a quiz shows no grade until its review opens."""
        try:
            found = self.client.call("mod_quiz_get_user_attempts", {"quizid": quiz_id, "status": "finished"})
        except (InvalidTokenError, ThrottledError):
            raise
        except CanvasError as exc:
            if exc.status not in HIDDEN:
                raise
            return []
        return [a.get("timefinish") or a.get("timemodified") or 0 for a in found.get("attempts") or []]

    def _store_quiz(self, q: dict) -> dict | None:
        quiz = {"assignment_id": q["coursemodule"], "quiz_id": q["id"], "question_count": None,
                "time_limit": (q.get("timelimit") or 0) // 60 or None,
                "allowed_attempts": q.get("attempts") or -1,  # Moodle's 0 and Canvas's -1: as many as you want
                "unlock_at": stamp(q.get("timeopen")), "lock_at": stamp(q.get("timeclose")), "hide_results": None,
                "read_for": ""}
        self.conn.execute(
            """INSERT OR REPLACE INTO quizzes(assignment_id, quiz_id, question_count, time_limit, allowed_attempts,
                 unlock_at, lock_at, hide_results, read_for)
               VALUES (:assignment_id, :quiz_id, :question_count, :time_limit, :allowed_attempts, :unlock_at, :lock_at,
                 :hide_results, :read_for)""", quiz)
        return quiz_info(quiz)

    def _grade_only(self, course: dict, item: dict) -> dict:
        """A graded column that is neither an assignment nor a quiz: the exam typed into the gradebook, a forum."""
        row = self._base_row(course, GRADE_ITEM_BASE + item["id"], plain(item.get("itemname")) or "(unnamed)", None)
        module, cmid = item.get("itemmodule"), item.get("cmid")
        row.update({
            "html_url": (f"{self.url}/mod/{module}/view.php?id={cmid}" if module and cmid
                         else f"{self.url}/grade/report/user/index.php?id={course['id']}"),
            "points_possible": item.get("grademax"), "sub_state": "graded", **_graded(item),
        })
        return row

    # -- announcements and forums ---------------------------------------------------------

    def _forums(self, cid: int, *, news: bool) -> list[dict]:
        listed = self.batch("mod_forum_get_forums_by_courses", {"courseids": self.course_ids})
        return [f for f in listed if f.get("course") == cid and (f.get("type") == "news") == news]

    def _threads(self, forum: dict, order: int, size: int) -> list[dict]:
        try:
            found = self.client.call("mod_forum_get_forum_discussions",
                                     {"forumid": forum["id"], "sortorder": order, "page": 0, "perpage": size})
        except (InvalidTokenError, ThrottledError):
            raise
        except CanvasError as exc:
            if exc.status not in HIDDEN:
                raise
            return []
        return found.get("discussions") or []

    def announcements(self, course: dict, quiet: bool) -> None:
        cid = course["id"]
        bodies = self.bodies.setdefault(cid, [])
        for forum in self._forums(cid, news=True):
            for d in self._threads(forum, NEWEST_FIRST, NEWS_PAGE):
                title = plain(d.get("name") or d.get("subject")) or "(untitled)"
                attachments = d.get("attachments") or []
                bodies.append((f"Announcement \"{title}\"", d.get("message"), attachments))
                self.store_announcement(course, {
                    "id": d["discussion"], "course_id": cid, "title": title,
                    "message_text": html_to_text(d.get("message")), "author": d.get("userfullname"),
                    "posted_at": stamp(d.get("created")),
                    "html_url": f"{self.url}/mod/forum/discuss.php?d={d['discussion']}",
                    "material": json.dumps({
                        "files": [self.file_id(key) for key, _ in self._attached(attachments, d.get("message"))],
                        "links": [url for url, _ in refs(d.get("message"), self.url).links]}, ensure_ascii=False),
                }, quiet)
        self.read.setdefault(cid, set()).add("announcements")

    def discussions(self, course: dict, quiet: bool) -> None:
        cid = course["id"]
        seen = []
        for forum in self._forums(cid, news=False):
            forum_name = plain(forum.get("name"))
            for d in self._threads(forum, NEWEST_POST_FIRST, FORUM_PAGE):
                tid = d["discussion"]
                prev = self.conn.execute("SELECT * FROM discussions WHERE id = ?", (tid,)).fetchone()
                title = plain(d.get("name") or d.get("subject")) or "(untitled)"
                row = {
                    "id": tid, "course_id": cid,
                    "title": title if title == forum_name or not forum_name else f"{forum_name}: {title}",
                    "message_text": html_to_text(d.get("message")) or None, "author": d.get("userfullname"),
                    "posted_at": stamp(d.get("created")),
                    "last_reply_at": stamp(d.get("timemodified")) if d.get("numreplies") else None,
                    "due_at": stamp(forum.get("duedate")), "lock_at": stamp(forum.get("cutoffdate")),
                    # Only whether it is graded: no assignment row answers to a forum's course-module id.
                    "assignment_id": forum.get("cmid") if forum.get("grade_forum") or forum.get("assessed") else None,
                    "require_initial_post": int(forum.get("type") == "qanda"),
                    "participated": prev["participated"] if prev else None,
                    "replies": prev["replies"] if prev else None,
                    "html_url": f"{self.url}/mod/forum/discuss.php?d={tid}",
                }
                seen.append(tid)
                changed = prev is None or prev["last_reply_at"] != row["last_reply_at"]
                if changed and (not quiet or extras.recent(self, row)):
                    posts = self._posts(tid)
                    if posts is not None:
                        mine = {p["id"] for p in posts if (p.get("author") or {}).get("id") == self.me}
                        replies = [p for p in posts if p.get("parentid") in mine and p["id"] not in mine]
                        before = None if prev is None or prev["replies"] is None else set(json.loads(prev["replies"]))
                        row["participated"] = int(bool(mine))
                        row["replies"] = json.dumps(sorted(p["id"] for p in replies))
                        new = [p for p in replies if before is not None and p["id"] not in before]
                        if new:
                            self.emit(quiet, "discussion_reply", course, tid, {
                                "title": row["title"], "url": row["html_url"],
                                "replies": [{"author": (p.get("author") or {}).get("fullname"),
                                                "text": html_to_text(p.get("message"))[:500]} for p in new]})
                extras.store_discussion(self, course, row, quiet, new=prev is None)
        self._deactivate("discussions", cid, seen)

    def _posts(self, discussion_id: int) -> list[dict] | None:
        try:
            return self.client.call("mod_forum_get_discussion_posts", {"discussionid": discussion_id}).get("posts") or []
        except (InvalidTokenError, ThrottledError):
            raise
        except CanvasError:
            return None

    # -- the material catalog -----------------------------------------------------------------

    def _attached(self, attachments: list[dict], body: str | None) -> list[tuple[str, dict]]:
        """(key, file) of what a text hands out: its attachments, then the LMS files its links point to."""
        found: dict[str, dict] = {}
        for f in attachments:
            if f.get("fileurl") and (key := self._key(f["fileurl"])):
                found.setdefault(key, f)
        for attrs, inner in ANCHOR.findall(body or ""):
            match = HREF.search(attrs)
            url = html.unescape(match[1]).strip() if match else ""
            key = self._key(url) if urlsplit(url).netloc == self.host else None
            name = unquote(PurePosixPath(urlsplit(url).path).name)
            if key and not IMAGE_NAME.search(name):
                found.setdefault(key, {"filename": name, "fileurl": url, "title": plain(inner)})
        return list(found.items())

    def _key(self, url: str) -> str | None:
        """What stays the same about a file while it lives: its place under pluginfile.php."""
        match = PLUGINFILE.match(urlsplit(url).path)
        return unquote(match["path"]) if match else None

    def _entry(self, f: dict, quiet: bool, **where) -> dict:
        parts = urlsplit(f["fileurl"])
        match = PLUGINFILE.match(parts.path)
        site = f"{parts.scheme}://{parts.netloc}{match['root']}"
        download = f"{site}/webservice/pluginfile.php{match['path']}"
        where.setdefault("html_url", f"{site}/pluginfile.php{match['path']}")
        return {"file": {"display_name": where.pop("name", None) or f.get("title") or f.get("filename"),
                         "filename": f.get("filename"), "content_type": f.get("mimetype"),
                         "size": f.get("filesize") or None, "updated_at": stamp(f.get("timemodified")),
                         "created_at": stamp(f.get("timecreated"))},
                "quiet": quiet, "download_url": download, **where}

    def files(self, course: dict, quiet: bool) -> None:
        cid = course["id"]
        sections = self.client.call("core_course_get_contents", {"courseid": cid})
        found: dict[int, dict] = {}
        links: dict[str, dict] = {}
        outline: list[tuple] = []
        texts = []
        for section in sections:
            if section.get("uservisible") is False:
                continue
            name = plain(section.get("name")) or "General"
            source = f"Section \"{name}\""
            texts.append((source, section.get("summary"), [], name))
            for m in section.get("modules") or []:
                if m.get("uservisible") is False:
                    continue
                kind = ITEM_KIND.get(m.get("modname"), str(m.get("modname") or "").capitalize())
                title = plain(m.get("name"))
                page = m.get("url") or f"{self.url}/course/view.php?id={cid}#module-{m['id']}"
                contents = [f for f in m.get("contents") or [] if f.get("fileurl")]
                content_id, outside = m.get("instance"), None
                if kind in ("File", "Folder"):
                    held = [f for f in contents if f.get("type") == "file" and self._key(f["fileurl"])]
                    ids = [self.file_id(f"{m['id']}:{f.get('filepath') or '/'}{f.get('filename')}") for f in held]
                    for fid, f in zip(ids, held):
                        # A Resource is one document under the activity's name; a Folder keeps its files' own.
                        alone = kind == "File" and len(held) == 1
                        folder = None if kind == "File" else f"{title}{(f.get('filepath') or '/').rstrip('/')}"
                        found[fid] = self._entry(f, quiet, name=title if alone else None, source=source, module=name,
                                                 folder=folder, html_url=page)
                    if kind == "File" and ids:
                        content_id = ids[0]
                elif kind == "Assignment":
                    content_id = m["id"]
                elif kind == "ExternalUrl" and contents:
                    outside = contents[0]["fileurl"]
                    self._link(links, outside, title, source, name, None, module_item=True)
                if kind in ("Label", "Page"):
                    texts.append((source, m.get("description"), [], name))
                    title = title or plain(m.get("description"))[:200]
                outline.append((cid, len(outline), name, None, kind, title, content_id, page, outside))
        self.conn.execute("DELETE FROM module_items WHERE course_id = ?", (cid,))
        self.conn.executemany("INSERT INTO module_items(course_id, seq, module, section, kind, title, content_id,"
                              " html_url, external_url) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", outline)

        for where, body, attachments, module in texts + [(*b, None) for b in self.bodies.get(cid, [])]:
            for key, f in self._attached(attachments, body):
                found.setdefault(self.file_id(key), self._entry(f, quiet, source=where, module=module))
            for url, text in refs(body, self.url).links:
                self._link(links, url, text, where, module, None)
        seen = self._store_files(course, found, {})
        seen_links = self._store_links(course, links, quiet)
        if {"assignments", "announcements"} <= self.read.get(cid, set()):
            self._deactivate("files", cid, seen)
            self._deactivate("links", cid, seen_links)
        mark_duplicates(self.conn, cid, term_year(course["term_start"], course["name"], None) or self.now.year)

    # -- people and the calendar -----------------------------------------------------------------

    def staff(self, course: dict, quiet: bool) -> None:
        """The course contacts: whoever the university shows as its teachers. Moodle gives no email here."""
        listed = self.batch("core_course_get_courses_by_field",
                            {"field": "ids", "value": ",".join(str(i) for i in self.course_ids)})
        contacts = next((c.get("contacts") or [] for c in listed.get("courses") or [] if c.get("id") == course["id"]), [])
        self.conn.execute("DELETE FROM course_staff WHERE course_id = ?", (course["id"],))
        for p in contacts:
            self.conn.execute("INSERT OR REPLACE INTO course_staff(course_id, user_id, name, role, email)"
                              " VALUES (?, ?, ?, 'teacher', NULL)", (course["id"], p["id"], plain(p.get("fullname"))))
        set_meta(self.conn, f"staff_read:{course['id']}", self.now_iso)

    def calendar(self, courses: list[dict], quiet: bool) -> None:
        by_id = {c["id"]: c for c in courses}
        if not by_id:
            return
        start = self.now - timedelta(days=1)
        raw = self.client.call("core_calendar_get_calendar_events", {
            "events": {"courseids": list(by_id)},
            "options": {"userevents": 0, "siteevents": 0, "timestart": int(start.timestamp()),
                        "timeend": int((self.now + extras.CALENDAR_AHEAD).timestamp())}})
        seen = []
        for ev in raw.get("events") or []:
            course = by_id.get(ev.get("courseid"))
            if course is None or ev.get("modulename") or not ev.get("visible", 1):
                continue
            begins, lasts = ev.get("timestart"), ev.get("timeduration") or 0
            row = {"id": ev["id"], "course_id": course["id"], "title": plain(ev.get("name")) or "(untitled)",
                   "start_at": stamp(begins), "end_at": stamp(begins + lasts) if begins and lasts else None,
                   "all_day": 0, "location": plain(ev.get("location")) or None,
                   "description": html_to_text(ev.get("description")) or None,
                   "html_url": f"{self.url}/calendar/view.php?view=day&course={course['id']}&time={begins}"}
            seen.append(row["id"])
            extras.store_event(self, course, row, quiet)
        extras.drop_events(self, timefmt.iso(start), seen)


    # -- messages and notifications ----------------------------------------------------------------

    def inbox(self, courses: list[dict], quiet: bool) -> None:
        """What the course contacts wrote to the student. Conversations come newest first: past the first one
        unchanged since the last read, or too old, nothing is new. Reading them marks nothing as read."""
        by_id = {c["id"]: c for c in courses}
        teaches: dict[int, set[int]] = {}
        for r in self.conn.execute("SELECT course_id, user_id FROM course_staff"):
            if r["course_id"] in by_id:
                teaches.setdefault(r["user_id"], set()).add(r["course_id"])
        since = timefmt.iso(self.now - extras.INBOX_SINCE)
        found = self.client.call("core_message_get_conversations", {"userid": self.me, "limitnum": extras.INBOX_PAGE})
        for c in found.get("conversations") or []:
            last = stamp(max((m.get("timecreated") or 0 for m in c.get("messages") or []), default=0))
            prev = self.conn.execute("SELECT last_message_at FROM inbox_threads WHERE id = ?", (c["id"],)).fetchone()
            if prev is not None and prev["last_message_at"] == last or (last or "") < since:
                break
            if any(m.get("id") in teaches for m in c.get("members") or []):
                self._conversation(c, teaches, by_id, quiet)
            self.conn.execute("INSERT OR REPLACE INTO inbox_threads(id, last_message_at) VALUES (?, ?)", (c["id"], last))

    def _conversation(self, c: dict, teaches: dict, by_id: dict, quiet: bool) -> None:
        full = self.client.call("core_message_get_conversation_messages",
                                {"currentuserid": self.me, "convid": c["id"], "limitnum": 50, "newest": 1})
        names = {m.get("id"): plain(m.get("fullname")) for m in full.get("members") or []}
        for m in reversed(full.get("messages") or []):  # newest first
            author = m.get("useridfrom")
            if author not in teaches or self.conn.execute("SELECT 1 FROM inbox_messages WHERE id = ?",
                                                          (m["id"],)).fetchone():
                continue
            course_id = next(iter(teaches[author])) if len(teaches[author]) == 1 else 0
            row = {"id": m["id"], "conversation_id": c["id"], "course_id": course_id,
                   "subject": plain(c.get("name")) or None, "author": names.get(author),
                   "body": html_to_text(m.get("text")).strip(), "created_at": stamp(m.get("timecreated")),
                   "attachments": "[]"}
            self.conn.execute(
                """INSERT INTO inbox_messages(id, conversation_id, course_id, subject, author, body, created_at,
                     attachments)
                   VALUES (:id, :conversation_id, :course_id, :subject, :author, :body, :created_at, :attachments)""",
                row)
            course = by_id.get(course_id) or {"id": None, "name": None}
            if not quiet:
                _record_message(self, course, row, f"{self.url}/message/index.php?convid={c['id']}")

    def notifications(self, courses: list[dict], quiet: bool) -> None:
        """The site's notifications (the bell), newest first; reading them marks none as read."""
        known = {c["id"] for c in courses}
        found = self.client.call("message_popup_get_popup_notifications",
                                 {"useridto": self.me, "newestfirst": 1, "limit": extras.INBOX_PAGE, "offset": 0})
        for n in found.get("notifications") or []:
            try:
                custom = json.loads(n.get("customdata") or "{}")
            except ValueError:
                custom = {}
            course_id = custom.get("courseid") if isinstance(custom, dict) else None
            url = n.get("contexturl") or ""
            self.conn.execute(
                """INSERT INTO notifications(id, course_id, subject, text, url, component, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                (n["id"], course_id if course_id in known else None, plain(n.get("subject")) or None,
                 html_to_text(n.get("fullmessagehtml") or n.get("text") or n.get("smallmessage")).strip() or None,
                 url if urlsplit(url).netloc == self.host else None, n.get("component"), stamp(n.get("timecreated"))))


def _record_message(s, course: dict, row: dict, url: str) -> None:
    """A new_message event, under its course when it has one."""
    payload = {"course": course["name"], "course_id": course["id"], "subject": row["subject"], "author": row["author"],
               "text": row["body"][:1500], "attachments": [], "url": url}
    s.conn.execute("INSERT INTO events(kind, course_id, ref_id, payload, created_at) VALUES (?, ?, ?, ?, ?)",
                   ("new_message", course["id"], row["id"], json.dumps(payload, ensure_ascii=False), s.now_iso))
    s.events += 1


def _same_number(shown: str, score: float) -> bool:
    try:
        return float(shown.replace(",", ".")) == score
    except ValueError:
        return False


def _graded(item: dict | None) -> dict:
    """A gradebook column as the store keeps a grade: the number, how Moodle words it when it is not just that
    number (a scale's «Aprobado», a letter), when, and the professor's comment."""
    # A column without a weight (a scale like «Present/Absent», a hidden one) does not add up to the course total.
    counts = None if not item else int(item.get("weightraw") is not None)
    if not item or item.get("graderaw") is None:
        return {"score": None, "grade": None, "graded_at": None, "feedback": "{}", "counts": counts}
    score = float(item["graderaw"])
    shown = plain(item.get("gradeformatted"))
    when = stamp(item.get("gradedategraded"))
    comment = html_to_text(item.get("feedback"))
    feedback = {"comments": [{"id": item["id"], "author": None, "at": when, "text": comment, "files": []}],
                "rubric": []} if comment else {}
    return {"score": score, "grade": None if shown in ("", "-") or _same_number(shown, score) else shown,
            "graded_at": when, "feedback": json.dumps(feedback, ensure_ascii=False), "counts": counts}

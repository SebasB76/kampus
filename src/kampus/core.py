"""Reusable, read-only core for a university's LMS: its Canvas, or its Moodle.

It holds the read-only client of each LMS (GET-only for Canvas, read functions only for Moodle), the local
SQLite store and its sync, material download/indexing, and read-side queries; the CLI and the MCP server both
build on it. Which LMS it is comes with the university (`cfg.lms`): everything past the client and the sync is
the same code.

Gentle with Canvas: background work spaces its requests, downloads at most
`max_mb_per_sync` of material a run (only syllabi download on their own), and follows at most
CATALOG_BUDGET links a run to the material only they lead to. A token Canvas refused (401) is not used again,
and after Canvas kept throttling nothing reads it for a while, unless the reader is
`explicit` (a command the student ran); a successful read clears both.
"""

from __future__ import annotations

import hashlib
import logging
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from kampus import outside_links as _outside_links
from kampus import materials as _materials
from kampus import store as _store
from kampus import sync as _sync
from kampus import timefmt
from kampus.canvas import CanvasClient, InvalidTokenError, ThrottledError
from kampus.config import MOODLE, CoreConfig, lms_token, load_config, now_utc
from kampus.moodle import MoodleClient

log = logging.getLogger(__name__)
REFUSED_KEY = "canvas_token_refused"  # fingerprint of the token Canvas answered 401
PAUSED_KEY = "canvas_paused_until"    # after Canvas kept throttling, no reads before this
PAUSE = timedelta(hours=1)
CATALOG_BUDGET = 60  # reads a background sync spends on Pages and files that only a link leads to


def token_fingerprint(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()[:16]


@dataclass
class Campus:
    cfg: CoreConfig = field(default_factory=load_config)
    background: bool = False  # paced, and a material budget per run
    explicit: bool = False    # the student asked for this read: try even a refused token or during a pause
    _conn: sqlite3.Connection | None = None
    _client: CanvasClient | MoodleClient | None = None
    _client_token: str | None = None

    @property
    def conn(self) -> sqlite3.Connection:
        if self._conn is None:
            self._conn = _store.connect(self.cfg.db_path)
        return self._conn

    @property
    def client(self) -> CanvasClient | MoodleClient:
        token = lms_token(self.cfg.lms)
        if self._client is None or token != self._client_token:  # the renewal may swap the token meanwhile
            # Commit before every read: a sync holding the write lock while it waits on the LMS made a button
            # press that writes give up after SQLite's 30 s busy timeout («database is locked»).
            make = MoodleClient if self.cfg.lms == MOODLE else CanvasClient
            self._client = make(self.cfg.canvas_url, token,
                                interval=self.cfg.request_interval if self.background else 0.0,
                                before_request=self.conn.commit)
            self._client_token = token
        return self._client

    def now(self) -> datetime:
        return now_utc()

    def refused_token(self) -> str | None:
        """The fingerprint of the current token if Canvas refused it (401)."""
        refused = _store.get_meta(self.conn, REFUSED_KEY)
        return refused if refused == token_fingerprint(lms_token(self.cfg.lms)) else None

    @contextmanager
    def _reading(self) -> Iterator[CanvasClient | MoodleClient]:
        if not self.explicit:
            if self.refused_token():
                raise InvalidTokenError(f"The {self.cfg.lms_label} token is invalid or expired (401); it won't be used "
                                        "again until you run `kampus login` with a new one.", 401)
            paused = timefmt.parse(_store.get_meta(self.conn, PAUSED_KEY))
            if paused and self.now() < paused:
                raise ThrottledError(f"the LMS asked to slow down; reading it again from "
                                     f"{paused.astimezone(self.cfg.tz):%H:%M}", 429)
        client = self.client
        try:
            yield client
        except InvalidTokenError:
            _store.set_meta(self.conn, REFUSED_KEY, token_fingerprint(self._client_token or ""))
            self.conn.commit()
            raise
        except ThrottledError:
            _store.set_meta(self.conn, PAUSED_KEY, timefmt.iso(self.now() + PAUSE))
            self.conn.commit()
            raise
        _store.delete_meta(self.conn, REFUSED_KEY, PAUSED_KEY)
        self.conn.commit()

    def _sync(self) -> _sync.SyncReport:
        with self._reading() as client:
            report = _sync.sync(self.conn, client, self.cfg, self.now(),
                                budget=CATALOG_BUDGET if self.background else None)
        self.refresh_plan()
        return report

    def refresh_plan(self):
        """Rewrite the week's plan page if the student has one (plan.py); its path, or None."""
        from kampus import plan as _plan
        try:
            return _plan.refresh(self.cfg.data_dir, lambda: (
                _plan.build(self.conn, self.now(), self.cfg.tz, self.cfg.lms, self.cfg.passing_grade),
                self.cfg.tz, self.cfg.university))
        except Exception as exc:  # the page is a convenience: a sync never fails over it
            log.warning("kampus: couldn't update the plan page (%s)", exc)
            return None

    def sync(self, *, materials: bool = False) -> _sync.SyncReport:
        with _store.sync_lock(self.cfg.data_dir):
            report = self._sync()
        if materials:
            with _store.material_lock(self.cfg.data_dir), self._reading() as client:
                _materials.sync_materials(self.conn, client, self.cfg,
                                          budget_mb=self.cfg.max_mb_per_sync if self.background else None)
        return report

    def is_stale(self, max_age_minutes: int) -> bool:
        last = _sync.last_sync(self.conn)
        return last is None or self.now() - last > timedelta(minutes=max_age_minutes)

    def ensure_fresh(self, max_age_minutes: int | None = None, *, wait: bool = True) -> _sync.SyncReport | None:
        """Sync when the saved copy is older than `max_age_minutes`. With `wait` off, a sync already running
        (the poll's, which paces its reads) is not waited for: the saved copy answers meanwhile."""
        minutes = self.cfg.cache_minutes if max_age_minutes is None else max_age_minutes
        if not self.is_stale(minutes):
            return None
        with _store.sync_lock(self.cfg.data_dir, wait=wait) as locked:
            if not locked or not self.is_stale(minutes):  # the sync this one waited for just refreshed it
                return None
            return self._sync()

    def download(self, file_id: int, *, index: bool = True):
        with _store.material_lock(self.cfg.data_dir), self._reading() as client:
            path = _materials.download(self.conn, client, self.cfg, file_id)
            row = self.conn.execute("SELECT index_status FROM files WHERE id = ?", (file_id,)).fetchone()
            ext = path.suffix.lower().lstrip(".")
            if index and ext in _materials.READABLE and not (row and row["index_status"]):
                _materials.index(self.conn, file_id)
            return path

    def read_scans(self, *, seconds: float | None = None, file_id: int | None = None) -> int | None:
        """OCR the scanned pages still waiting (materials.read_scans), one run at a time: None while another
        is going. The pages of one file (a bot just downloaded it and wants its text now) do not wait for it."""
        if file_id is not None:
            return _materials.read_scans(self.conn, self.cfg, seconds=seconds, file_id=file_id)
        with _store.file_lock(self.cfg.data_dir, "ocr.lock", wait=False) as locked:
            if not locked:
                return None
            return _materials.read_scans(self.conn, self.cfg, seconds=seconds, background=self.background)

    def fetch_link(self, link_id: int, *, retry: bool = False) -> int:
        """Open an outside link of the catalog without a login and index what it leads to (no Canvas read)."""
        return _outside_links.fetch(self.conn, self.cfg, link_id, self.now(), retry=retry)

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None




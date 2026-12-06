"""University packs: what kampus knows about a university beyond "it runs Canvas" or "it runs Moodle".

A pack is one TOML file in this folder (espol.toml is the model for a Canvas, mount-orange.toml for a Moodle): the
address of its campus, which LMS it is, its time zone and its quirks. `search` matches a student's words against the
packs first and then against Instructure's public school directory, the one the Canvas mobile app searches, so a
Canvas university needs a pack only when it is missing there or behaves differently. Moodle has no such directory:
a Moodle university is reached by its address (`detect_moodle` recognizes it) or by a pack.
"""

from __future__ import annotations

import os
import tomllib
import unicodedata
from dataclasses import dataclass
from importlib import resources
from urllib.parse import urlsplit

import requests

DIRECTORY = "https://canvas.instructure.com"
MAX_RESULTS = 8
MOODLE_PATH_DEPTH = 2  # a Moodle often lives under a folder: uni.edu/moodle, uni.edu/campus/virtual


class DirectoryError(Exception):
    pass


@dataclass(frozen=True)
class University:
    name: str
    canvas_url: str
    timezone: str | None = None
    token_lifetime_minutes: int | None = None
    aliases: tuple[str, ...] = ()
    lms: str = "canvas"
    passing_grade: float | None = None  # the final grade out of 100 that passes a course, where the university sets one

    @property
    def host(self) -> str:
        return urlsplit(self.canvas_url).netloc


def fold(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().split())


def normalize_url(value: str, *, keep_path: bool = False) -> str:
    """`canvas.uni.edu/login` → `https://canvas.uni.edu`; with `keep_path`, `uni.edu/moodle/` → `https://uni.edu/moodle`."""
    value = value.strip()
    parts = urlsplit(value if "://" in value else "https://" + value)
    if not parts.netloc:
        raise ValueError(value)
    return f"{parts.scheme}://{parts.netloc}" + (parts.path.rstrip("/") if keep_path else "")


def packs() -> list[University]:
    found = []
    for entry in sorted(resources.files(__name__).iterdir(), key=lambda e: e.name):
        if not entry.name.endswith(".toml"):
            continue
        data = tomllib.loads(entry.read_text(encoding="utf-8"))
        lifetime = data.get("token_lifetime_minutes")
        lms = str(data.get("lms") or "canvas")
        found.append(University(name=str(data["name"]),
                                canvas_url=normalize_url(str(data.get("url") or data["canvas_url"]),
                                                         keep_path=lms == "moodle"),
                                timezone=data.get("timezone"),
                                token_lifetime_minutes=int(lifetime) if lifetime else None,
                                aliases=tuple(str(a) for a in data.get("aliases", [])), lms=lms,
                                passing_grade=float(data["passing_grade"]) if data.get("passing_grade") else None))
    return found


def by_url(url: str) -> University | None:
    host = urlsplit(url).netloc
    return next((u for u in packs() if u.host == host), None)


def detect_moodle(address: str) -> University | None:
    """The Moodle at this address, if it is one: asked the way its mobile app asks before any login. The address a
    student copies from the browser carries a page after the site's own folder, so each folder is tried in turn."""
    from kampus import moodle
    from kampus.canvas import CanvasError

    parts = urlsplit(normalize_url(address, keep_path=True))
    folders = [step for step in parts.path.split("/") if step][:MOODLE_PATH_DEPTH]
    for depth in range(len(folders) + 1):
        base = "/".join([f"{parts.scheme}://{parts.netloc}", *folders[:depth]])
        try:
            site = moodle.public_config(base)
        except CanvasError:
            return None
        if site:
            return University(name=str(site.get("sitename") or parts.netloc).strip(),
                              canvas_url=normalize_url(str(site["wwwroot"]), keep_path=True), lms="moodle")
    return None


def search(words: str) -> list[University]:
    """Packs whose name or alias carries these words, then the directory's matches, one per Canvas."""
    wanted = fold(words)
    if not wanted:
        return []
    found = [u for u in packs() if any(wanted in fold(n) for n in (u.name, *u.aliases))]
    seen = {u.host for u in found}
    for u in _directory(words):
        if u.host not in seen:
            seen.add(u.host)
            found.append(u)
    return found[:MAX_RESULTS]


def _directory(words: str) -> list[University]:
    base = (os.environ.get("KAMPUS_DIRECTORY") or DIRECTORY).rstrip("/")
    try:
        response = requests.get(f"{base}/api/v1/accounts/search", params={"name": words, "per_page": MAX_RESULTS},
                                headers={"User-Agent": "kampus"}, timeout=15)
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise DirectoryError(f"Couldn't search the Canvas school directory ({type(exc).__name__}).") from exc
    found = []
    for row in rows if isinstance(rows, list) else []:
        domain, name = str(row.get("domain") or ""), str(row.get("name") or "").strip()
        try:
            found.append(University(name=name or domain, canvas_url=normalize_url(domain)))
        except ValueError:
            continue
    return found

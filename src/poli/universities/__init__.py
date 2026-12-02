"""University packs: what poli knows about a university beyond "it runs Canvas".

A pack is one TOML file in this folder (espol.toml is the model): the address of its Canvas, its time zone and its
quirks. `search` matches a student's words against the packs first and then against Instructure's public school
directory, the one the Canvas mobile app searches, so a university needs a pack only when it is missing there
or behaves differently.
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


class DirectoryError(Exception):
    pass


@dataclass(frozen=True)
class University:
    name: str
    canvas_url: str
    timezone: str | None = None
    token_lifetime_minutes: int | None = None
    aliases: tuple[str, ...] = ()

    @property
    def host(self) -> str:
        return urlsplit(self.canvas_url).netloc


def fold(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return " ".join(plain.lower().split())


def normalize_url(value: str) -> str:
    """`canvas.uni.edu/login` → `https://canvas.uni.edu`."""
    value = value.strip()
    parts = urlsplit(value if "://" in value else "https://" + value)
    if not parts.netloc:
        raise ValueError(value)
    return f"{parts.scheme}://{parts.netloc}"


def packs() -> list[University]:
    found = []
    for entry in sorted(resources.files(__name__).iterdir(), key=lambda e: e.name):
        if not entry.name.endswith(".toml"):
            continue
        data = tomllib.loads(entry.read_text(encoding="utf-8"))
        lifetime = data.get("token_lifetime_minutes")
        found.append(University(name=str(data["name"]), canvas_url=normalize_url(str(data["canvas_url"])),
                                timezone=data.get("timezone"),
                                token_lifetime_minutes=int(lifetime) if lifetime else None,
                                aliases=tuple(str(a) for a in data.get("aliases", []))))
    return found


def by_url(url: str) -> University | None:
    host = urlsplit(url).netloc
    return next((u for u in packs() if u.host == host), None)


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
    base = (os.environ.get("POLI_DIRECTORY") or DIRECTORY).rstrip("/")
    try:
        response = requests.get(f"{base}/api/v1/accounts/search", params={"name": words, "per_page": MAX_RESULTS},
                                headers={"User-Agent": "poli"}, timeout=15)
        response.raise_for_status()
        rows = response.json()
    except (requests.RequestException, ValueError) as exc:
        raise DirectoryError(f"No pude buscar en el directorio de Canvas ({type(exc).__name__}).") from exc
    found = []
    for row in rows if isinstance(rows, list) else []:
        domain, name = str(row.get("domain") or ""), str(row.get("name") or "").strip()
        try:
            found.append(University(name=name or domain, canvas_url=normalize_url(domain)))
        except ValueError:
            continue
    return found

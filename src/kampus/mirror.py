"""`kampus files mirror`: the course files as a tidy folder tree of the student's own, one folder per course and week.

    <to>/<course>/Week 03/Capítulo 3 - Derivadas.pdf
    <to>/<course>/Información del curso/Políticas del curso.pdf   (a module with no week in its name)

A file goes under its week when the course names its weeks (week.labels on its module, section, folder or name),
else under its module or folder, else under «Other». Copies of another file and last term's versions stay out.

Only what's new is copied, and nothing the student has is ever overwritten or deleted: the meta key
`mirrored:<file_id>:<folder>` remembers the LMS version each file was copied at, for each mirror folder. A file the LMS changed since is copied again
beside the old one, as «<name> (updated YYYY-MM-DD).<ext>», so notes taken on the first copy survive. A file
already at the target that kampus didn't put there is left alone.
"""

from __future__ import annotations

import json
import mimetypes
import re
import shutil
from pathlib import Path

from kampus import queries, timefmt, week
from kampus.canvas import CanvasError
from kampus.store import get_meta, set_meta

KEY = "mirrored:{}:{}"  # file id, the mirror's folder: one record per folder
UNSAFE = re.compile(r'[\x00-\x1f/\\:*?"<>|]+')


def clean(name: str, limit: int = 120) -> str:
    """A name that is a valid file name on Linux, macOS and Windows."""
    name = " ".join(UNSAFE.sub(" - ", name).split()).strip(" .-")
    return name[:limit].rstrip(" .") or "untitled"


def folder_for(f: dict) -> str:
    weeks = week.labels(f.get("module"), f.get("section"), f.get("folder"), f["file"])
    if weeks:
        return f"Week {min(weeks):02d}"
    for value in (f.get("module"), f.get("folder")):
        if value and value != "unfiled":
            return clean(value.split("/")[0], 60)
    return "Other"


def _target(root: Path, f: dict) -> Path:
    ext = f["extension"] or (mimetypes.guess_extension(f.get("mime") or "") or "").lstrip(".")
    name = clean(Path(f["file"]).stem if ext and Path(f["file"]).suffix.lstrip(".").lower() == ext else f["file"])
    return root / clean(f["course"], 80) / folder_for(f) / (f"{name}.{ext}" if ext else name)


def _updated_name(path: Path, version: str | None) -> Path:
    day = (version or "")[:10] or "new"
    candidate = path.with_name(f"{path.stem} (updated {day}){path.suffix}")
    n = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem} (updated {day}, {n}){path.suffix}")
        n += 1
    return candidate


def plan(conn, ids: list[int] | None, file_ids: set[int] | None, root: Path) -> list[dict]:
    """What a mirror would do with each file: copy, update, or nothing."""
    out = []
    for f in queries.files(conn, ids):
        if f["copy_of"] or f["previous_term"] or (file_ids is not None and f["id"] not in file_ids) or f["id"] < 0:
            continue
        target = _target(root, f)
        done = json.loads(get_meta(conn, KEY.format(f["id"], root)) or "null")
        version = conn.execute("SELECT updated_at FROM files WHERE id = ?", (f["id"],)).fetchone()[0]
        if done and Path(done["path"]).exists():
            action = "same" if done["version"] == version else "update"
            if action == "update":
                target = _updated_name(Path(done["path"]), version)
        elif target.exists():
            action = "theirs"
        else:
            action = "copy"
        out.append({"file_id": f["id"], "file": f["file"], "course": f["course"], "folder": folder_for(f),
                     "action": action, "target": str(target), "version": version, "size": f["size"]})
    return out


def mirror(campus, ids: list[int] | None, file_ids: set[int] | None, root: Path, *, dry_run: bool = False) -> dict:
    conn = campus.conn
    steps = plan(conn, ids, file_ids, root)
    copied, updated, skipped = [], [], []
    for s in steps:
        if s["action"] in ("same", "theirs"):
            continue
        if dry_run:
            (updated if s["action"] == "update" else copied).append(s)
            continue
        try:
            source = campus.download(s["file_id"])
        except (CanvasError, KeyError, OSError) as exc:
            skipped.append({**s, "reason": str(exc)})
            continue
        target = Path(s["target"])
        if not target.suffix and source.suffix:  # the LMS's name had none; the downloaded file does
            target = target.with_name(target.name + source.suffix)
            s = {**s, "target": str(target)}
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        set_meta(conn, KEY.format(s["file_id"], root), json.dumps({"path": str(target), "version": s["version"],
                                                              "at": timefmt.iso(campus.now())}))
        conn.commit()
        (updated if s["action"] == "update" else copied).append(s)
    return {"to": str(root), "dry_run": dry_run, "copied": copied, "updated": updated, "skipped": skipped,
            "already": sum(1 for s in steps if s["action"] == "same"),
            "not_ours": [s for s in steps if s["action"] == "theirs"]}

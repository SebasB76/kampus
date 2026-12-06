"""Settings, the token file and the clock.

Everything lives in the user's folders, so `uvx kampus` works from anywhere:
  KAMPUS_HOME  config folder: config.toml (optional), university.toml (what `kampus login` chose: the university, its
             address and whether it runs Canvas or Moodle) and token.env (default ~/.config/kampus)
  KAMPUS_DATA  data folder: the SQLite copy and downloaded material, over [storage] data_dir
                   (default ~/.local/share/kampus)
  KAMPUS_NOW   ISO-8601 timestamp with offset that replaces the current time (tests)
"""

from __future__ import annotations

import json
import os
import tempfile
import tomllib
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

from kampus import universities


def _xdg(var: str, fallback: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / fallback)


CANVAS, MOODLE = "canvas", "moodle"
LMS_LABEL = {CANVAS: "Canvas", MOODLE: "Moodle"}
TOKEN_KEY = {CANVAS: "CANVAS_TOKEN", MOODLE: "MOODLE_TOKEN"}  # apart, so a token never goes to the other campus


class ConfigError(Exception):
    pass


@dataclass(frozen=True)
class CoreConfig:
    canvas_url: str  # the LMS's address, whichever LMS it runs
    lms: str
    university: str
    token_lifetime: timedelta | None  # set when this Canvas kills tokens early: kampus then keeps a renewal chain
    cache_minutes: int
    tz: ZoneInfo
    material_extensions: tuple[str, ...]
    max_file_mb: float
    max_mb_per_sync: float
    request_interval: float
    data_dir: Path
    config_path: Path
    passing_grade: float | None  # out of 100: [grades] passing_grade, else the university's; None when neither says
    raw: dict = field(repr=False)

    @property
    def url(self) -> str:
        return self.canvas_url

    @property
    def lms_label(self) -> str:
        return LMS_LABEL[self.lms]

    @property
    def db_path(self) -> Path:
        return self.data_dir / "kampus.db"

    @property
    def materials_dir(self) -> Path:
        return self.data_dir / "materials"


def home() -> Path:
    return Path(os.environ.get("KAMPUS_HOME") or _xdg("XDG_CONFIG_HOME", ".config") / "kampus")


def config_path() -> Path:
    return home() / "config.toml"


def secrets_path() -> Path:
    return home() / "token.env"


def university_path() -> Path:
    return home() / "university.toml"


def save_university(url: str, name: str, timezone_name: str | None, lms: str = CANVAS) -> None:
    """What `kampus login` chose. Its own file, so the student's config.toml is never rewritten."""
    lines = [f"url = {json.dumps(url)}", f"name = {json.dumps(name, ensure_ascii=False)}"]
    if lms != CANVAS:
        lines.append(f"lms = {json.dumps(lms)}")
    if timezone_name:
        lines.append(f"timezone = {json.dumps(timezone_name)}")
    path = university_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def saved_university() -> dict:
    try:
        return tomllib.loads(university_path().read_text(encoding="utf-8"))
    except (FileNotFoundError, tomllib.TOMLDecodeError):
        return {}


def section(raw: dict, name: str) -> dict:
    value = raw.get(name, {})
    if not isinstance(value, dict):
        raise ConfigError(f"[{name}] in config.toml must be a section")
    return value


def load_config(path: Path | None = None) -> CoreConfig:
    path = path or config_path()
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except tomllib.TOMLDecodeError as exc:
        raise ConfigError(f"config.toml has a format error: {exc}") from exc

    canvas = section(raw, "canvas")
    general = section(raw, "general")
    material = section(raw, "material")
    storage = section(raw, "storage")
    grading = section(raw, "grades")

    chosen = saved_university()
    if canvas.get("url") and str(canvas["url"]).rstrip("/") != chosen.get("url"):
        chosen = {}  # config.toml points at another Canvas: the name and time zone login saved are not its own
    canvas_url = str(canvas.get("url") or chosen.get("url") or "").rstrip("/")
    if not canvas_url:
        raise ConfigError("You haven't picked your university yet: run `kampus login`.")
    if not canvas_url.startswith(("https://", "http://")):
        raise ConfigError("canvas.url must start with https://")
    pack = universities.by_url(canvas_url)
    lms = str(chosen.get("lms") or (pack and pack.lms) or CANVAS)
    if lms not in LMS_LABEL:
        raise ConfigError(f"Unknown LMS \"{lms}\": kampus reads Canvas and Moodle.")

    tz_name = str(general.get("timezone") or chosen.get("timezone") or (pack and pack.timezone) or "UTC")
    try:
        tz = ZoneInfo(tz_name)
    except Exception as exc:
        raise ConfigError(f"invalid timezone: {tz_name!r}") from exc

    lifetime = canvas.get("token_lifetime_minutes", pack.token_lifetime_minutes if pack else None)
    if lms != CANVAS:
        lifetime = None

    return CoreConfig(
        canvas_url=canvas_url,
        lms=lms,
        university=str(canvas.get("name") or chosen.get("name") or (pack and pack.name) or urlsplit(canvas_url).netloc),
        token_lifetime=timedelta(minutes=int(lifetime)) if lifetime else None,
        cache_minutes=max(0, int(canvas.get("cache_minutes", 10))),
        tz=tz,
        material_extensions=tuple(str(e).lower().lstrip(".") for e in material.get("extensions", ["pdf", "pptx", "docx", "doc", "xlsx"])),
        max_file_mb=float(material.get("max_file_mb", 200)),
        max_mb_per_sync=max(0.0, float(material.get("max_mb_per_sync", 50))),
        request_interval=max(0.0, float(canvas.get("request_interval_seconds", 0.5))),
        data_dir=Path(os.path.expanduser(os.environ.get("KAMPUS_DATA") or storage.get("data_dir")
                                         or _xdg("XDG_DATA_HOME", ".local/share") / "kampus")),
        config_path=path,
        passing_grade=float(grading.get("passing_grade") or (pack and pack.passing_grade) or 0) or None,
        raw=raw,
    )


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def load_secret_values(path: Path | None = None) -> dict[str, str]:
    path = path or secrets_path()
    try:
        return parse_env_file(path)
    except FileNotFoundError as exc:
        raise ConfigError("No token saved yet: run `kampus login`.") from exc


def update_secret_values(values: dict[str, str], *, remove: tuple[str, ...] = (),
                         path: Path | None = None) -> bool:
    """Atomically update selected keys in the gitignored secrets file.

    Values are never returned or logged. The replacement is written beside the target,
    fsynced, chmodded to 0600 and then renamed over it, so readers see either complete file.
    """
    path = path or secrets_path()
    try:
        original = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        original = ""
    wanted = set(values)
    removed = set(remove) - wanted
    seen: set[str] = set()
    lines: list[str] = []
    for line in original.splitlines():
        key = line.split("=", 1)[0].strip() if "=" in line and not line.lstrip().startswith("#") else None
        if key in removed:
            continue
        if key in wanted:
            if key not in seen:
                lines.append(f"{key}={values[key]}")
                seen.add(key)
            continue
        lines.append(line)
    lines.extend(f"{key}={value}" for key, value in values.items() if key not in seen)
    updated = "\n".join(lines) + "\n"
    if updated == original:
        os.chmod(path, 0o600)
        return False

    path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent,
                                         prefix=f".{path.name}.", delete=False) as tmp:
            tmp_name = tmp.name
            tmp.write(updated)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.chmod(tmp_name, 0o600)
        os.replace(tmp_name, path)
    finally:
        if tmp_name:
            Path(tmp_name).unlink(missing_ok=True)
    return True


def lms_token(lms: str, path: Path | None = None) -> str:
    token = load_secret_values(path).get(TOKEN_KEY[lms], "")
    if not token:
        raise ConfigError("No token saved yet: run `kampus login`.")
    return token


def canvas_token(path: Path | None = None) -> str:
    return lms_token(CANVAS, path)


def local_timezone() -> str | None:
    """The computer's own time zone by name, where the system tells it: TZ, or what /etc/localtime points to."""
    name = (os.environ.get("TZ") or "").lstrip(":") or os.path.realpath("/etc/localtime").partition("/zoneinfo/")[2]
    try:
        ZoneInfo(name)
    except Exception:
        return None
    return name


def now_utc() -> datetime:
    override = os.environ.get("KAMPUS_NOW")
    if override:
        value = datetime.fromisoformat(override)
        if value.tzinfo is None:
            raise ConfigError("KAMPUS_NOW must include a time zone")
        return value.astimezone(timezone.utc)
    return datetime.now(timezone.utc)

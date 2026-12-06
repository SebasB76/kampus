"""kampus's scheduled jobs: a systemd user timer on Linux, a LaunchAgent on macOS.

- `RENEW`: `kampus renew` every 10 minutes, only for a university whose Canvas kills tokens early
  (`cfg.token_lifetime`): a computer asleep or off for longer than that lifetime cuts the chain, and the next
  `kampus login` starts a new one.
- `BRIEF`: `kampus brief --notify` once a day (07:00 unless the student picks another time). A computer asleep at
  that hour shows it when it wakes up: systemd's `Persistent=true`, launchd's own catch-up of calendar jobs.
"""

from __future__ import annotations

import os
import plistlib
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Job:
    name: str          # systemd unit name
    label: str         # launchd label
    args: tuple[str, ...]
    what: str          # "automatic renewal", as a sentence names it
    every_seconds: int | None = None


RENEW = Job("kampus-renew", "dev.kampus.renew", ("renew",), "automatic renewal", every_seconds=600)
BRIEF = Job("kampus-brief", "dev.kampus.brief", ("brief", "--notify"), "morning brief")
DEFAULT_TIME = "07:00"
TIME = re.compile(r"^([01]?\d|2[0-3]):([0-5]\d)$")


def parse_time(value: str) -> tuple[int, int]:
    found = TIME.match(value.strip())
    if not found:
        raise ValueError(f"«{value}» is not a time of day: use 24-hour HH:MM, e.g. 07:00 or 6:30.")
    return int(found[1]), int(found[2])


def _command(job: Job) -> list[str]:
    # uvx runs from a cache folder that `uv cache clean` deletes: the timer needs an installed command
    exe = shutil.which("kampus")
    if exe is None or "/.cache/uv/" in exe or "/uv/archive" in exe:
        raise RuntimeError(f"To schedule the {job.what}, install the command with `uv tool install kampus` "
                           f"(or `pipx install kampus`) and run `kampus {' '.join(job.args[:1])} --install` again.")
    return [exe, *job.args]


def _systemd_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"


def _launch_agent(job: Job) -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{job.label}.plist"


def _run(*cmd: str) -> None:
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def _when(job: Job, at: tuple[int, int] | None) -> str:
    return "every 10 minutes" if job.every_seconds else f"every day at {at[0]:02d}:{at[1]:02d}"


def install(job: Job = RENEW, at: tuple[int, int] | None = None) -> str:
    try:
        command = _command(job)
    except RuntimeError as exc:
        return f"⚠ {exc}"
    when = _when(job, at)
    try:
        if sys.platform == "darwin":
            path = _launch_agent(job)
            path.parent.mkdir(parents=True, exist_ok=True)
            plist = {"Label": job.label, "ProgramArguments": command}
            if job.every_seconds:
                plist |= {"StartInterval": job.every_seconds, "RunAtLoad": True}
            else:
                plist["StartCalendarInterval"] = {"Hour": at[0], "Minute": at[1]}
            path.write_bytes(plistlib.dumps(plist))
            subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
            _run("launchctl", "load", "-w", str(path))
            return f"✓ {job.what.capitalize()} installed (LaunchAgent, {when})."
        if shutil.which("systemctl"):
            folder = _systemd_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{job.name}.service").write_text(
                f"[Unit]\nDescription=kampus: {job.what}\n\n"
                f"[Service]\nType=oneshot\nExecStart={' '.join(command)}\n", encoding="utf-8")
            timer = (f"OnActiveSec=1min\nOnBootSec=1min\nOnUnitActiveSec={job.every_seconds}s\n" if job.every_seconds
                     else f"OnCalendar=*-*-* {at[0]:02d}:{at[1]:02d}:00\nPersistent=true\n")
            (folder / f"{job.name}.timer").write_text(
                f"[Unit]\nDescription=kampus: {job.what}, {when}\n\n"
                f"[Timer]\n{timer}\n[Install]\nWantedBy=timers.target\n", encoding="utf-8")
            _run("systemctl", "--user", "daemon-reload")
            _run("systemctl", "--user", "enable", "--now", f"{job.name}.timer")
            return f"✓ {job.what.capitalize()} installed (systemd timer, {when})."
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else exc
        return f"⚠ Couldn't install the {job.what}: {detail}"
    return (f"⚠ I don't know how to schedule tasks on this system. Schedule `kampus {' '.join(job.args)}` "
            f"{when} with whatever task scheduler you have.")


def uninstall(job: Job = RENEW) -> str:
    if sys.platform == "darwin":
        path = _launch_agent(job)
        if not path.exists():
            return f"No {job.what} was installed."
        subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
        path.unlink()
        return f"Removed the {job.what}."
    timer = _systemd_dir() / f"{job.name}.timer"
    if not timer.exists():
        return f"No {job.what} was installed."
    subprocess.run(["systemctl", "--user", "disable", "--now", f"{job.name}.timer"], capture_output=True)
    timer.unlink()
    (_systemd_dir() / f"{job.name}.service").unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    return f"Removed the {job.what}."


def installed(job: Job = RENEW) -> str | None:
    """How it is scheduled ("systemd timer, every day at 07:00"), or None."""
    if sys.platform == "darwin":
        path = _launch_agent(job)
        if not path.exists():
            return None
        plist = plistlib.loads(path.read_bytes())
        at = plist.get("StartCalendarInterval")
        return f"LaunchAgent, {_when(job, (at['Hour'], at['Minute']) if at else None)}"
    timer = _systemd_dir() / f"{job.name}.timer"
    if not timer.exists():
        return None
    found = re.search(r"OnCalendar=\S+ (\d\d):(\d\d)", timer.read_text(encoding="utf-8"))
    return f"systemd timer, {_when(job, (int(found[1]), int(found[2])) if found else None)}"

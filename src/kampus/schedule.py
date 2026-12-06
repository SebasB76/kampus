"""Run `kampus renew` every 10 minutes: a systemd user timer on Linux, a LaunchAgent on macOS.

Only for a university whose Canvas kills tokens early (`cfg.token_lifetime`): a computer asleep or off for longer
than that lifetime cuts the chain, and the next `kampus login` starts a new one.
"""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path

NAME = "kampus-renew"
LABEL = "dev.kampus.renew"
EVERY_SECONDS = 600


def _command() -> list[str]:
    # uvx runs from a cache folder that `uv cache clean` deletes: the timer needs an installed command
    exe = shutil.which("kampus")
    if exe is None or "/.cache/uv/" in exe or "/uv/archive" in exe:
        raise RuntimeError("To renew on its own, install the command with `uv tool install kampus` "
                           "(or `pipx install kampus`) and run `kampus renew --install` again.")
    return [exe, "renew"]


def _systemd_dir() -> Path:
    return Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "systemd" / "user"


def _launch_agent() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def _run(*cmd: str) -> None:
    subprocess.run(cmd, check=True, capture_output=True, text=True)


def install() -> str:
    try:
        command = _command()
    except RuntimeError as exc:
        return f"⚠ {exc}"
    try:
        if sys.platform == "darwin":
            path = _launch_agent()
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(plistlib.dumps({"Label": LABEL, "ProgramArguments": command,
                                             "StartInterval": EVERY_SECONDS, "RunAtLoad": True}))
            subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
            _run("launchctl", "load", "-w", str(path))
            return "✓ Automatic renewal installed (LaunchAgent, every 10 minutes)."
        if shutil.which("systemctl"):
            folder = _systemd_dir()
            folder.mkdir(parents=True, exist_ok=True)
            (folder / f"{NAME}.service").write_text(
                f"[Unit]\nDescription=Renew kampus's Canvas token\n\n"
                f"[Service]\nType=oneshot\nExecStart={' '.join(command)}\n", encoding="utf-8")
            (folder / f"{NAME}.timer").write_text(
                f"[Unit]\nDescription=Renew kampus's Canvas token every 10 minutes\n\n"
                f"[Timer]\nOnActiveSec=1min\nOnBootSec=1min\nOnUnitActiveSec={EVERY_SECONDS}s\n\n"
                f"[Install]\nWantedBy=timers.target\n", encoding="utf-8")
            _run("systemctl", "--user", "daemon-reload")
            _run("systemctl", "--user", "enable", "--now", f"{NAME}.timer")
            return "✓ Automatic renewal installed (systemd timer, every 10 minutes)."
    except (OSError, subprocess.CalledProcessError) as exc:
        detail = exc.stderr.strip() if isinstance(exc, subprocess.CalledProcessError) and exc.stderr else exc
        return f"⚠ Couldn't install the automatic renewal: {detail}"
    return ("⚠ I don't know how to schedule tasks on this system. Schedule `kampus renew` every 10 minutes "
            "with whatever task scheduler you have.")


def uninstall() -> str:
    if sys.platform == "darwin":
        path = _launch_agent()
        if not path.exists():
            return "No automatic renewal was installed."
        subprocess.run(["launchctl", "unload", str(path)], capture_output=True)
        path.unlink()
        return "Removed the automatic renewal."
    timer = _systemd_dir() / f"{NAME}.timer"
    if not timer.exists():
        return "No automatic renewal was installed."
    subprocess.run(["systemctl", "--user", "disable", "--now", f"{NAME}.timer"], capture_output=True)
    timer.unlink()
    (_systemd_dir() / f"{NAME}.service").unlink(missing_ok=True)
    subprocess.run(["systemctl", "--user", "daemon-reload"], capture_output=True)
    return "Removed the automatic renewal."


def installed() -> str | None:
    if sys.platform == "darwin":
        return "LaunchAgent, every 10 minutes" if _launch_agent().exists() else None
    return "systemd timer, every 10 minutes" if (_systemd_dir() / f"{NAME}.timer").exists() else None

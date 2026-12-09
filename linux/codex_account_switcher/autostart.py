from __future__ import annotations

import os
import shlex
from pathlib import Path

from .paths import APP_ID, autostart_command, autostart_file


def is_enabled(path: Path | None = None) -> bool:
    return (path or autostart_file()).is_file()


def desktop_entry() -> str:
    command = autostart_command()
    if command is None:
        raise RuntimeError("Could not determine how to start Codex Account Switcher.")
    command = [*command, "--hidden"]
    return "\n".join(
        [
            "[Desktop Entry]",
            "Type=Application",
            "Name=Codex Account Switcher",
            "Comment=Switch saved Codex accounts",
            f"Exec={shlex.join(command)}",
            f"Icon={APP_ID}",
            "Terminal=false",
            "StartupNotify=false",
            "X-GNOME-Autostart-enabled=true",
            "",
        ]
    )


def enable(path: Path | None = None) -> None:
    target = path or autostart_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(desktop_entry(), encoding="utf-8")
    os.chmod(target, 0o644)


def disable(path: Path | None = None) -> None:
    try:
        (path or autostart_file()).unlink()
    except FileNotFoundError:
        pass


def set_enabled(enabled: bool, path: Path | None = None) -> None:
    if enabled:
        enable(path)
    else:
        disable(path)

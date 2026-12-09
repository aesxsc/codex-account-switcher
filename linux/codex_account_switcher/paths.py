from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from . import APP_ID

STORE_DIR_NAME = APP_ID


def _expand(value: str | None) -> Path | None:
    if not value:
        return None
    return Path(value).expanduser()


def data_home(environ: dict[str, str] | None = None) -> Path:
    """Return the private switcher data directory.

    CODEX_SWITCHER_DATA_HOME wins (the Windows client uses the same override),
    then XDG_DATA_HOME, then ~/.local/share.
    """
    env = os.environ if environ is None else environ
    override = _expand(env.get("CODEX_SWITCHER_DATA_HOME"))
    if override is not None:
        return override
    xdg = _expand(env.get("XDG_DATA_HOME"))
    base = xdg if xdg is not None else Path.home() / ".local" / "share"
    return base / STORE_DIR_NAME


def codex_home(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    override = _expand(env.get("CODEX_HOME"))
    return override if override is not None else Path.home() / ".codex"


def config_home(environ: dict[str, str] | None = None) -> Path:
    env = os.environ if environ is None else environ
    xdg = _expand(env.get("XDG_CONFIG_HOME"))
    return xdg if xdg is not None else Path.home() / ".config"


def autostart_file(environ: dict[str, str] | None = None) -> Path:
    return config_home(environ) / "autostart" / f"{APP_ID}.desktop"


def launcher_path() -> Path | None:
    """Locate an executable that can start the GUI from a desktop session."""
    installed = shutil.which(APP_ID)
    if installed:
        return Path(installed).resolve()
    repo_launcher = Path(__file__).resolve().parent.parent / APP_ID
    if repo_launcher.is_file():
        return repo_launcher
    return None


def autostart_command() -> list[str] | None:
    launcher = launcher_path()
    if launcher is not None:
        return [str(launcher), "gui"]
    if sys.argv and Path(sys.argv[0]).is_file():
        return [sys.executable, str(Path(sys.argv[0]).resolve()), "gui"]
    return None


def icon_candidates() -> list[Path]:
    here = Path(__file__).resolve().parent
    return [
        here / "resources" / "icon.png",
        here.parent / "assets" / "account-switcher-logo.png",
        here.parent.parent / "assets" / "account-switcher-logo.png",
        Path.home() / ".local" / "share" / "icons" / "hicolor" / "512x512" / "apps" / f"{APP_ID}.png",
        Path("/usr/share/icons/hicolor/512x512/apps") / f"{APP_ID}.png",
    ]


def icon_path() -> Path | None:
    for candidate in icon_candidates():
        if candidate.is_file():
            return candidate
    return None


def system_language() -> str:
    for name in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(name)
        if not value:
            continue
        code = value.split(".", 1)[0].split("_", 1)[0].split("-", 1)[0].lower()
        if code == "zh":
            return "simplifiedChinese"
        if code == "it":
            return "italian"
        if code == "en":
            return "english"
    return "english"

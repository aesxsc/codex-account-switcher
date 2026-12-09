# Linux port

This directory contains a native Linux client for Codex Account Switcher. It is
an independent, source-based port of the macOS and Windows application for
people who use the Codex CLI. It keeps the upstream account registry, isolated
credential snapshots, usage cache, subscription cache, and reset log formats, so
saved profiles can be moved between platforms.

The port does not require Codex Desktop. Switching replaces the active Codex CLI
login (`$CODEX_HOME/auth.json`) atomically, verifies the installed account, and
restores the previous login if verification fails. Existing CLI sessions keep
running; new sessions use the selected account.

## Features

- Saved accounts with isolated `auth.json` snapshots
- One-click switching from a KDE/GNOME system-tray menu or the main window
- Register the current Codex CLI login as a profile
- Add accounts through the browser sign-in flow (`codex app-server` login)
- Weekly and 5-hour usage, banked reset credits, and reset timestamps
- Live ChatGPT subscription details with the same 401 renewal and 6-hour
  backoff rules as the upstream core
- Opt-in "use resets before expiry" automation at 10, 5, and 1 minutes before a
  credit expires, with a crash-resilient local log
- Account notes, reordering, low-usage notifications, and the same
  English/Simplified Chinese/Italian localization tables
- One-time import from a mounted Windows installation of the switcher

The Linux port intentionally omits Codex Desktop process management (there is
no Linux Desktop app) and the macOS/Windows self-updater. Everything that acts
on Codex CLI accounts, usage, subscriptions, and reset credits is implemented.

## Requirements

- Linux with a graphical session (X11 or Wayland)
- Python 3.10 or newer
- PyQt6
- Codex CLI available as `codex` (or set `CODEX_CLI_PATH`)

Install PyQt6 on common distributions:

```bash
sudo pacman -S python-pyqt6        # Arch / Manjaro
sudo apt install python3-pyqt6     # Debian / Ubuntu
sudo dnf install python3-qt6       # Fedora
```

On KDE, the tray icon uses the StatusNotifier/AppIndicator protocol provided by
the desktop. On GNOME, install the AppIndicator extension if tray icons are
hidden.

## Install

```bash
./linux/install.sh
```

This installs the app under `~/.local`, adds a desktop-menu entry and icon, and
creates `codex-account-switcher` plus the `cas` shortcut in `~/.local/bin`.
Make sure `~/.local/bin` is on `PATH`.

Useful variants:

```bash
./linux/install.sh --autostart     # also start in the tray at login
./linux/install.sh --uninstall     # remove the app, keep saved accounts
PREFIX=/usr/local ./linux/install.sh
```

Open it from the application menu or run:

```bash
codex-account-switcher          # tray app
cas list                         # text listing
```

You can also run directly from the checkout without installing:

```bash
./linux/codex-account-switcher gui
```

## Moving accounts from Windows

The port reads the Windows data directory directly and copies only the local
profile snapshots into the Linux store. It never modifies the Windows data.

```bash
# Automatic detection under /media/windows, /mnt/windows, or /media/*
./linux/codex-account-switcher import

# Explicit path (the folder containing accounts.json)
./linux/codex-account-switcher import \
  "/media/windows/Users/<name>/AppData/Local/Codex Account Switcher"
```

In the GUI, click **Import from Windows…**. If a Windows installation is found,
the app asks for confirmation; otherwise it opens a folder picker. Existing
Linux accounts are kept, the current active login is registered first, and the
Windows profiles are merged by account ID/email. Importing again updates the
saved snapshots instead of creating duplicates.

Imported accounts do not require another browser sign-in. The login snapshots
are ordinary Codex `auth.json` files; Codex refreshes them as needed. The
Windows installation remains usable.

## Command line

```text
codex-account-switcher list [--json]
codex-account-switcher current [--json]
codex-account-switcher switch <number|email|name|id> [--refresh]
codex-account-switcher add [--name NAME]          # register current login
codex-account-switcher login [--name NAME]        # browser sign-in
codex-account-switcher remove <account> [-y]
codex-account-switcher note <account> [NOTE]
codex-account-switcher move <account> up|down
codex-account-switcher import [PATH] [--no-caches]
codex-account-switcher refresh [--usage-only]
codex-account-switcher settings [options]
codex-account-switcher gui [--hidden]
```

`switch` writes the selected snapshot to `$CODEX_HOME/auth.json` atomically,
reads it back to confirm the account ID/email, updates `lastUsedAt` and
`activeAccountID`, and restores the previous credential if any step fails.

## Data and security

- Store: `$XDG_DATA_HOME/codex-account-switcher` (default
  `~/.local/share/codex-account-switcher`), overridable with
  `CODEX_SWITCHER_DATA_HOME`.
- Codex home: `$CODEX_HOME` (default `~/.codex`).
- Store directories are `0700`; `accounts.json`, `auth.json`, caches, settings,
  and the reset log are `0600`.
- Credential writes use a temporary file in the same directory, fsync, and an
  atomic rename.
- Tokens are never printed, logged, or sent anywhere except to the OpenAI
  endpoints that Codex itself uses.
- Switching does not delete or rotate the Windows copy.

## Development

```bash
cd linux
python3 -m unittest discover -s tests -v
```

The tests cover credential parsing, atomic storage, switching and rollback,
Windows migration, usage normalization, subscription transport, reset
scheduling, app-server integration (via a fake Codex executable), and an
offscreen GUI smoke test.

`codex app-server` is experimental. The port uses it only with an isolated
`CODEX_HOME` per saved profile for login, usage, identity renewal, and reset
consumption, matching the upstream core protocol.

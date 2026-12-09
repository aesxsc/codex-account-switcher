<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/account-switcher-logo-white.png">
    <img src="assets/account-switcher-logo.png" width="96" height="96" alt="Codex Account Switcher logo">
  </picture>
</p>

<h1 align="center">Codex Account Switcher</h1>

<p align="center">
  <strong>Switch Codex accounts on macOS, Windows, and Linux.</strong><br>
  Add accounts once, then choose when you need them. No Terminal commands or config-file editing.
</p>

<p align="center">
  <a href="https://github.com/liuzhao1225/codex-account-switcher/releases"><img alt="Release" src="https://img.shields.io/github/v/release/liuzhao1225/codex-account-switcher?sort=semver&label=release&color=2563eb"></a>
  <img alt="macOS 14 or later" src="https://img.shields.io/badge/macOS-14%2B-171513?logo=apple&logoColor=white">
  <img alt="macOS Universal (Apple Silicon & Intel)" src="https://img.shields.io/badge/macOS-Universal%20(arm64%20%2B%20x86__64)-171513">
  <img alt="Windows 10/11 x64" src="https://img.shields.io/badge/Windows-10%2F11%20x64-171513">
  <img alt="Linux" src="https://img.shields.io/badge/Linux-source%20build-171513?logo=linux&logoColor=white">
  <a href="LICENSE"><img alt="License: MIT" src="https://img.shields.io/badge/License-MIT-171513"></a>
</p>

<p align="center">
  <a href="https://github.com/liuzhao1225/codex-account-switcher/releases/latest/download/Codex-Account-Switcher-macos-universal.dmg"><b>Download free for Mac</b></a> ·
  <a href="https://github.com/liuzhao1225/codex-account-switcher/releases/latest/download/Codex-Account-Switcher-windows-x64.exe"><b>Download free for Windows</b></a> ·
  <a href="https://liuzhao1225.github.io/codex-account-switcher/"><b>Website</b></a> ·
  <a href="https://github.com/liuzhao1225/codex-account-switcher/discussions"><b>Discussions</b></a>
</p>

<p align="center">
  English · <a href="README.zh-CN.md">中文</a>
</p>

![Native macOS Codex Account Switcher showing saved Codex profiles, usage, and account switching from the menu bar](assets/codex-account-switcher-hero.png)

<p align="center">Created and maintained by <a href="https://liuzhao1225.github.io/codex-account-switcher/about/creator/">Zhao Liu (GitHub: liuzhao1225)</a> · <a href="https://x.com/liuzhao_666">X</a> · <a href="https://space.bilibili.com/1263732318">Bilibili</a></p>

Codex Account Switcher is a free, open-source native app for managing multiple authorized Codex accounts on macOS, Windows, and Linux. Add personal, work, or client accounts through browser sign-in once, then switch accounts from the macOS menu bar, Windows system tray, or the Linux tray/window client.

When you confirm a switch, the app updates `~/.codex/auth.json` atomically and verifies the target identity. On macOS and Windows it also closes and reopens Codex Desktop when installed and running; Linux switches the CLI login without requiring Codex Desktop. Saved account profiles stay local on your computer.

## Download

Get the [latest unified release](https://github.com/liuzhao1225/codex-account-switcher/releases/latest) with SHA-256 checksums:

| Platform | Requirements | Download and install |
| --- | --- | --- |
| macOS | macOS 14+, Apple Silicon & Intel (`arm64` + `x86_64`) | [Download DMG](https://github.com/liuzhao1225/codex-account-switcher/releases/latest/download/Codex-Account-Switcher-macos-universal.dmg), open it, and drag the app to Applications |
| Windows | Windows 10/11, x64 | [Download EXE](https://github.com/liuzhao1225/codex-account-switcher/releases/latest/download/Codex-Account-Switcher-windows-x64.exe) and run it; no separate .NET or Swift SDK required |
| Linux | X11 or Wayland, Python 3.10+, PyQt6 | Build from source with `./linux/install.sh`; see the [Linux port](linux/README.md) |

## Features

| Feature | Details |
| --- | --- |
| **Browser sign-in & local registration** | Add new accounts via Codex's browser login flow or register the currently active `~/.codex/auth.json` login. |
| **Safe Desktop & CLI handoff** | Closes Codex Desktop, saves the previous credential, installs and verifies the target credential, and reopens Desktop (or switches `auth.json` directly for CLI-only users). Restores the previous credential if verification fails. |
| **Usage & reset tracking** | Displays 7-day usage by default, optional exact 5-hour usage, selectable status-bar/tray percentage window, remaining banked reset counts, and configurable low-usage notifications. |
| **Live subscription dates** | Refreshes subscription validity, renewal, and delinquency details on both macOS and Windows, with inactive-account 401 token recovery and local caching. |
| **Use resets before expiry** | Opt-in automation that checks and consumes expiring `codexRateLimits` reset credits across saved accounts 10, 5, and 1 minute before expiry, backed by a bounded crash-resilient local log. |
| **Notes, ordering & localization** | Add custom account notes, reorder saved accounts in Manage Accounts, choose 3, 5, or 8 visible popover rows on macOS, and pick System Default, English, Simplified Chinese, or Italian. |

## Privacy & Architecture

- Saved profiles live in `~/Library/Application Support/Codex Account Switcher/` on macOS (`0700` directories, `0600` files), `%LOCALAPPDATA%\Codex Account Switcher\` on Windows (current-user ACLs), and `$XDG_DATA_HOME/codex-account-switcher` on Linux (`0700`/`0600`).
- Every `codex app-server` session runs with file-backed credentials (`cli_auth_credentials_store="file"`) and disables background plugin/app sync (`features.plugins=false`, `features.remote_plugin=false`, `features.apps=false`, `features.shell_snapshot=false`) so profile folders stay lightweight.
- macOS and Windows idle quota sessions expire after 90 seconds, releasing child processes between 5-minute background polls while reusing warm sessions during active UI interactions. The Linux port runs bounded one-shot `codex app-server` sessions for usage, login, and reset requests.
- No developer-operated proxy, telemetry, or third-party forecast polling is included.

## Development

```bash
git clone https://github.com/liuzhao1225/codex-account-switcher.git
cd codex-account-switcher
./scripts/run-tests.sh
./scripts/package-local-app.sh
```

### Project layout

```text
Sources/CodexAccountSwitcher/   Native macOS SwiftUI menu-bar app and AppKit/Sparkle adapters
Sources/SwitcherCore/           Shared account store, controller, switching, RPC, subscription & auto-reset
Sources/SwitcherHost/           Typed single-pass JSON stdio host for the Windows client
Sources/SwitcherPlatform/       Win32 private ACLs, extended-path cleanup, and atomic writes
windows/                        Native Windows WPF/tray client, adapters, and UI/integration checks
linux/                          Linux PyQt6 tray client, CLI, Windows import, installer, and tests
Tests/                          Unified Swift Testing suite (core, transport, live subscriptions, macOS UI)
scripts/                        Test runner, local packaging, and release verification scripts
docs/                           Architecture, shared-core protocol, testing, and release documentation
```

## Documentation

- [Documentation index](docs/README.md)
- [System design](docs/system-design.md)
- [Shared core & Windows host](docs/shared-core.md)
- [Testing](docs/testing.md)
- [Platform releases](docs/platform-releases.md)
- [Linux port](linux/README.md)

## License

Released under the [MIT License](LICENSE). Independent open-source project; not affiliated with or endorsed by OpenAI.

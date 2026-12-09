from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path
from typing import Any

from . import APP_NAME, SwitcherError, __version__
from . import autostart
from .model import format_timestamp
from .service import AccountRow, AccountService, account_row_json
from .store import Store
from .windows_import import describe_report, find_windows_store

LANGUAGE_NAMES = {
    "system": "System Default",
    "english": "English",
    "simplifiedChinese": "简体中文",
    "italian": "Italiano",
}


def _store_from_args(args: argparse.Namespace) -> Store:
    base = Path(args.data_home).expanduser() if args.data_home else None
    home = Path(args.codex_home).expanduser() if args.codex_home else None
    return Store(base, home)


def _service_from_args(args: argparse.Namespace) -> AccountService:
    service = AccountService(_store_from_args(args))
    service.load()
    return service


def _resolve(service: AccountService, value: str):
    return service.resolve(value)


def _usage_text(service: AccountService, usage: dict[str, Any] | None) -> str:
    if not usage:
        return "—"
    parts = []
    weekly = usage.get("remainingPercent")
    if isinstance(weekly, int):
        parts.append(f"{weekly}% weekly")
    if service.settings.shows_five_hour_usage:
        five = usage.get("fiveHourRemainingPercent")
        if isinstance(five, int):
            parts.append(f"{five}% 5h")
    credits = usage.get("resetCreditsRemaining")
    if isinstance(credits, int) and credits > 0:
        parts.append(f"{credits} reset{'s' if credits != 1 else ''}")
    return " · ".join(parts) if parts else "—"


def _print_rows(service: AccountService, rows: list[AccountRow]) -> None:
    if not rows:
        print("No saved accounts. Run `codex-account-switcher add` or `... import`.")
        return
    for index, row in enumerate(rows, 1):
        marker = "*" if row.is_active else " "
        print(f"{marker} {index:>2}. {row.profile.title}")
        if row.profile.labeled_email:
            print(f"      {row.profile.labeled_email}")
        details = [_usage_text(service, row.usage)]
        if row.usage_fetched_at:
            details.append(f"usage {format_timestamp(row.usage_fetched_at)}")
        if row.usage_error:
            details.append(row.usage_error)
        presentation = service.presentation(row)
        details.append(presentation["primary"])
        print(f"      {' · '.join(details)}")


def cmd_list(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    rows = service.rows()
    if args.json:
        payload = []
        for row in rows:
            payload.append(account_row_json(row, service.presentation(row)))
        print(json.dumps({"accounts": payload, "activeAccountID": service.registry.active_account_id}, ensure_ascii=False, indent=2))
        return 0
    _print_rows(service, rows)
    if service.last_error:
        print(f"warning: {service.last_error}", file=sys.stderr)
    return 0


def cmd_current(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    row = service.active_row()
    if row is None:
        print("No active Codex login is registered.")
        return 1
    if args.json:
        payload = account_row_json(row, service.presentation(row))
        print(json.dumps(payload, ensure_ascii=False, indent=2))
        return 0
    print(f"{row.profile.title} <{row.profile.email or 'no email'}>")
    print(f"Account ID: {row.profile.account_id or 'unknown'}")
    if row.usage:
        print(f"Usage: {_usage_text(service, row.usage)}")
    return 0


def cmd_switch(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    profile = _resolve(service, args.account)
    result = service.switch(profile.id)
    print(f"Switched to {result.profile.title} <{result.profile.email or 'no email'}>.")
    print("Existing Codex CLI sessions stay open; new CLI sessions use the selected account.")
    if args.refresh:
        print("Refreshing usage…", file=sys.stderr)
        errors = service.refresh_usage()
        if errors:
            print(f"Usage refresh finished with {len(errors)} error(s).", file=sys.stderr)
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    profile = service.register_current(args.name)
    print(f"Registered {profile.title} <{profile.email or 'no email'}> as the active account.")
    return 0


def cmd_login(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    print("Opening the Codex sign-in page in your browser…")
    print("Complete the sign-in there; this command waits for it.", file=sys.stderr)

    def open_browser(url: str) -> bool:
        import webbrowser

        return bool(webbrowser.open(url, new=2))

    profile = service.login_new_account(open_browser)
    if args.name:
        service.set_note(profile.id, args.name)
        profile = service.registry.find(profile.id) or profile
    print(f"Signed in and saved {profile.title} <{profile.email or 'no email'}>.")
    print(f"Use `codex-account-switcher switch {profile.id}` to activate it.")
    return 0


def _confirm(prompt: str, assume_yes: bool) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        return False
    try:
        answer = input(f"{prompt} [y/N] ").strip().casefold()
    except EOFError:
        return False
    return answer in ("y", "yes")


def cmd_remove(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    profile = _resolve(service, args.account)
    if not _confirm(f"Remove {profile.title} <{profile.email or 'no email'}>?", args.yes):
        print("Cancelled.")
        return 1
    service.remove(profile.id)
    print(f"Removed {profile.title}.")
    return 0


def cmd_note(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    profile = _resolve(service, args.account)
    if args.clear:
        note = ""
    elif args.note is not None:
        note = args.note
    else:
        print(f"Current note: {profile.note or '(none)'}")
        try:
            note = input("New note (blank removes it): ")
        except EOFError:
            return 1
    service.set_note(profile.id, note)
    print("Note updated.")
    return 0


def cmd_move(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    profile = _resolve(service, args.account)
    if args.direction == "up":
        moved = service.move_up(profile.id)
    else:
        moved = service.move_down(profile.id)
    print("Account moved." if moved else "The account is already at the edge.")
    return 0


def cmd_import(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    source = args.path
    if source is None:
        found = find_windows_store()
        if found is None:
            print(
                "No Windows Codex Account Switcher data was found. "
                "Pass the path to the Windows \"Codex Account Switcher\" folder.",
                file=sys.stderr,
            )
            return 1
        source = str(found)
        print(f"Found Windows account data at {found}")
    report = service.import_windows(source, import_caches=not args.no_caches)
    print(f"Imported from {report.source}: {describe_report(report)}.")
    for warning in report.warnings:
        print(f"warning: {warning}", file=sys.stderr)
    return 0


def cmd_refresh(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    total = len(service.registry.accounts)
    if total == 0:
        print("No saved accounts.")
        return 0

    def progress(title: str, completed: int, count: int) -> None:
        if sys.stderr.isatty():
            print(f"\rRefreshing usage {completed}/{count}: {title[:40]:<40}", end="", file=sys.stderr)
            if completed == count:
                print(file=sys.stderr)
        elif completed == count:
            print(f"Refreshed usage for {count} account(s).", file=sys.stderr)

    print(f"Refreshing usage for {total} account(s)…", file=sys.stderr)
    errors = service.refresh_usage(
        refresh_subscriptions=not args.usage_only, progress=progress
    )
    if not args.usage_only:
        subscription_errors = {
            key: value
            for key, value in (
                (row.profile.id.casefold(), row.subscription_error) for row in service.rows()
            )
            if value
        }
        for key, message in subscription_errors.items():
            errors.setdefault(key, message)
    service.reload()
    print(f"Refreshed {total - len(errors)} of {total} account(s).")
    for row in service.rows():
        print(f"  {row.profile.title}: {_usage_text(service, row.usage)}")
    if errors:
        print(f"{len(errors)} account(s) could not be refreshed:", file=sys.stderr)
        lookup = {profile.id.casefold(): profile for profile in service.registry.accounts}
        for key, message in errors.items():
            profile = lookup.get(key)
            print(f"  {profile.title if profile else key}: {message}", file=sys.stderr)
        return 1
    if service.last_error:
        print(f"warning: {service.last_error}", file=sys.stderr)
    return 0


def cmd_settings(args: argparse.Namespace) -> int:
    service = _service_from_args(args)
    changed = False
    if args.language is not None:
        service.set_language(args.language)
        changed = True
    if args.show_five_hour is not None:
        service.update_settings(shows_five_hour_usage=args.show_five_hour)
        changed = True
    if args.status_window is not None:
        service.update_settings(status_bar_usage_window=args.status_window)
        changed = True
    if args.low_usage_threshold is not None:
        if args.low_usage_threshold.casefold() in ("off", "none", "0"):
            service.set_low_usage_threshold(None)
        else:
            try:
                value = int(args.low_usage_threshold)
            except ValueError:
                print("error: threshold must be 1-99 or off.", file=sys.stderr)
                return 1
            service.set_low_usage_threshold(value)
        changed = True
    if args.auto_reset is not None:
        service.set_auto_reset_enabled(args.auto_reset)
        changed = True
    if args.launch_at_login is not None:
        try:
            autostart.set_enabled(args.launch_at_login)
        except RuntimeError as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        changed = True
    if changed:
        service.load()
    settings = service.settings
    if args.json:
        print(json.dumps(settings.to_json(), ensure_ascii=False, indent=2))
    else:
        print(f"Language: {LANGUAGE_NAMES.get(settings.language, settings.language)}")
        print(f"Status bar usage: {settings.status_bar_usage_window}")
        print(f"Show 5-hour usage: {'yes' if settings.shows_five_hour_usage else 'no'}")
        threshold = settings.low_usage_threshold
        print(f"Low usage reminder: {threshold}%" if threshold else "Low usage reminder: off")
        print(f"Auto reset before expiry: {'on' if settings.auto_reset_enabled else 'off'}")
        print(f"Launch at login: {'on' if autostart.is_enabled() else 'off'}")
    return 0


def cmd_gui(args: argparse.Namespace) -> int:
    from .gui import run_gui

    service = _service_from_args(args)
    return run_gui(service, hidden=args.hidden)


def cmd_version(args: argparse.Namespace) -> int:
    print(APP_NAME, __version__)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="codex-account-switcher",
        description="Switch saved Codex CLI accounts on Linux.",
    )
    parser.add_argument("--data-home", help="override the private switcher data folder")
    parser.add_argument("--codex-home", help="override CODEX_HOME")
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    subparsers = parser.add_subparsers(dest="command")

    list_parser = subparsers.add_parser("list", aliases=["accounts", "ls"], help="list saved accounts")
    list_parser.add_argument("--json", action="store_true")
    list_parser.set_defaults(func=cmd_list)

    current_parser = subparsers.add_parser("current", help="show the active account")
    current_parser.add_argument("--json", action="store_true")
    current_parser.set_defaults(func=cmd_current)

    switch_parser = subparsers.add_parser("switch", aliases=["use"], help="switch to a saved account")
    switch_parser.add_argument("account", help="number, email, name, or profile ID")
    switch_parser.add_argument("--refresh", action="store_true", help="refresh usage after switching")
    switch_parser.set_defaults(func=cmd_switch)

    add_parser = subparsers.add_parser("add", aliases=["register"], help="register the current Codex CLI login")
    add_parser.add_argument("--name", help="custom display name")
    add_parser.set_defaults(func=cmd_add)

    login_parser = subparsers.add_parser("login", help="sign in to a new account in the browser")
    login_parser.add_argument("--name", help="custom display name")
    login_parser.set_defaults(func=cmd_login)

    remove_parser = subparsers.add_parser("remove", aliases=["rm"], help="remove a saved account")
    remove_parser.add_argument("account")
    remove_parser.add_argument("--yes", "-y", action="store_true")
    remove_parser.set_defaults(func=cmd_remove)

    note_parser = subparsers.add_parser("note", help="edit an account note")
    note_parser.add_argument("account")
    note_parser.add_argument("note", nargs="?")
    note_parser.add_argument("--clear", action="store_true")
    note_parser.set_defaults(func=cmd_note)

    move_parser = subparsers.add_parser("move", help="reorder an account")
    move_parser.add_argument("account")
    move_parser.add_argument("direction", choices=("up", "down"))
    move_parser.set_defaults(func=cmd_move)

    import_parser = subparsers.add_parser("import", help="import accounts from the Windows app")
    import_parser.add_argument("path", nargs="?", help="Windows Codex Account Switcher folder or drive root")
    import_parser.add_argument("--no-caches", action="store_true")
    import_parser.set_defaults(func=cmd_import)

    refresh_parser = subparsers.add_parser("refresh", help="refresh usage and subscription data")
    refresh_parser.add_argument("--usage-only", action="store_true")
    refresh_parser.set_defaults(func=cmd_refresh)

    settings_parser = subparsers.add_parser("settings", help="view or change settings")
    settings_parser.add_argument("--language", choices=tuple(LANGUAGE_NAMES))
    settings_parser.add_argument("--show-five-hour", dest="show_five_hour", action="store_true", default=None)
    settings_parser.add_argument("--hide-five-hour", dest="show_five_hour", action="store_false")
    settings_parser.add_argument("--status-window", choices=("fiveHour", "weekly"))
    settings_parser.add_argument("--low-usage-threshold", metavar="PERCENT|off")
    settings_parser.add_argument("--auto-reset", dest="auto_reset", action="store_true", default=None)
    settings_parser.add_argument("--no-auto-reset", dest="auto_reset", action="store_false")
    settings_parser.add_argument("--launch-at-login", dest="launch_at_login", action="store_true", default=None)
    settings_parser.add_argument("--no-launch-at-login", dest="launch_at_login", action="store_false")
    settings_parser.add_argument("--json", action="store_true")
    settings_parser.set_defaults(func=cmd_settings)

    gui_parser = subparsers.add_parser("gui", help="open the tray application")
    gui_parser.add_argument("--hidden", action="store_true", help="start in the system tray")
    gui_parser.set_defaults(func=cmd_gui)

    version_parser = subparsers.add_parser("version", help="show the version")
    version_parser.set_defaults(func=cmd_version)
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        if os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"):
            args.hidden = False
            return cmd_gui(args)
        parser.print_help()
        return 0
    try:
        return int(args.func(args) or 0)
    except SwitcherError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("Cancelled.", file=sys.stderr)
        return 130
    except BrokenPipeError:
        try:
            sys.stdout.close()
        except OSError:
            pass
        return 0
    except Exception as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

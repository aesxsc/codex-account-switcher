#!/usr/bin/env bash
set -euo pipefail

# Install or remove the Linux port. User data is never touched.
#   ./linux/install.sh                 install for the current user
#   ./linux/install.sh --autostart     install and start in the tray at login
#   ./linux/install.sh --uninstall     remove the application, keep accounts
#   ./linux/install.sh --prefix DIR    custom install prefix (default ~/.local)

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd -- "$SCRIPT_DIR/.." && pwd)"
PREFIX="${PREFIX:-$HOME/.local}"
DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
AUTOSTART=0
UNINSTALL=0

while (($#)); do
    case "$1" in
        --uninstall) UNINSTALL=1 ;;
        --autostart) AUTOSTART=1 ;;
        --no-autostart) AUTOSTART=0 ;;
        --prefix)
            shift
            [[ $# -gt 0 ]] || { echo "error: --prefix needs a value" >&2; exit 2; }
            PREFIX="$1"
            ;;
        -h|--help)
            sed -n '2,12p' "$0"
            exit 0
            ;;
        *) echo "error: unknown option: $1" >&2; exit 2 ;;
    esac
    shift
done

BIN_DIR="$PREFIX/bin"
LIB_DIR="$PREFIX/lib/codex-account-switcher"
APP_FILE="$DATA_HOME/applications/codex-account-switcher.desktop"
ICON_FILE="$DATA_HOME/icons/hicolor/512x512/apps/codex-account-switcher.png"
AUTOSTART_FILE="$CONFIG_HOME/autostart/codex-account-switcher.desktop"
LAUNCHER="$BIN_DIR/codex-account-switcher"

remove_autostart() {
    rm -f -- "$AUTOSTART_FILE"
}

if ((UNINSTALL)); then
    remove_autostart
    rm -f -- "$LAUNCHER" "$BIN_DIR/cas" "$APP_FILE" "$ICON_FILE"
    rm -rf -- "$LIB_DIR"
    command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
    command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true
    echo "Removed Codex Account Switcher. Saved accounts in ${XDG_DATA_HOME:-$HOME/.local/share}/codex-account-switcher were kept."
    exit 0
fi

if ! command -v python3 >/dev/null 2>&1; then
    echo "error: python3 is required." >&2
    exit 1
fi
if ! python3 -c 'import PyQt6.QtWidgets' >/dev/null 2>&1; then
    echo "error: PyQt6 is required. Install it first, e.g.:" >&2
    echo "  sudo pacman -S python-pyqt6        # Arch / Manjaro" >&2
    echo "  sudo apt install python3-pyqt6     # Debian / Ubuntu" >&2
    echo "  sudo dnf install python3-qt6       # Fedora" >&2
    exit 1
fi

echo "Installing to $PREFIX…"
install -d -m 755 "$BIN_DIR" "$LIB_DIR" "$DATA_HOME/applications" "$(dirname -- "$ICON_FILE")"
rm -rf -- "$LIB_DIR/codex_account_switcher"
cp -a "$SCRIPT_DIR/codex_account_switcher" "$LIB_DIR/codex_account_switcher"
find "$LIB_DIR/codex_account_switcher" -type d -name '__pycache__' -prune -exec rm -rf {} + 2>/dev/null || true

if [[ -f "$REPO_DIR/assets/account-switcher-logo.png" ]]; then
    install -Dm644 "$REPO_DIR/assets/account-switcher-logo.png" "$ICON_FILE"
    install -Dm644 "$REPO_DIR/assets/account-switcher-logo.png" "$LIB_DIR/codex_account_switcher/resources/icon.png"
fi

cat > "$LAUNCHER" <<EOF
#!/usr/bin/env python3
import sys
sys.path.insert(0, "$LIB_DIR")
from codex_account_switcher.cli import main
raise SystemExit(main())
EOF
chmod 755 "$LAUNCHER"
ln -sfn codex-account-switcher "$BIN_DIR/cas"

cat > "$APP_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Codex Account Switcher
Comment=Switch saved Codex CLI accounts
Exec=$LAUNCHER
TryExec=$LAUNCHER
Icon=codex-account-switcher
Terminal=false
Categories=Utility;Development;
Keywords=codex;openai;account;switcher;
StartupNotify=false
EOF
chmod 644 "$APP_FILE"

if ((AUTOSTART)); then
    install -d -m 755 "$(dirname -- "$AUTOSTART_FILE")"
    cat > "$AUTOSTART_FILE" <<EOF
[Desktop Entry]
Type=Application
Name=Codex Account Switcher
Comment=Switch saved Codex accounts
Exec=$LAUNCHER gui --hidden
Icon=codex-account-switcher
Terminal=false
StartupNotify=false
X-GNOME-Autostart-enabled=true
EOF
    chmod 644 "$AUTOSTART_FILE"
else
    remove_autostart
fi

command -v update-desktop-database >/dev/null 2>&1 && update-desktop-database "$DATA_HOME/applications" >/dev/null 2>&1 || true
command -v gtk-update-icon-cache >/dev/null 2>&1 && gtk-update-icon-cache -f -t "$DATA_HOME/icons/hicolor" >/dev/null 2>&1 || true

echo "Installed: $LAUNCHER"
echo "Open it from the application menu, or run: codex-account-switcher"
echo "CLI: codex-account-switcher list | switch <account> | import"

#!/usr/bin/env bash
# Installs a `gitlog` launcher into ~/.local/bin and the Dolphin right-click menu.
# The launcher points at this checkout, so edits here take effect immediately.
#   ./install.sh            install
#   ./install.sh --uninstall
set -euo pipefail

SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BIN_DIR="$HOME/.local/bin"
MENU_DIR="${XDG_DATA_HOME:-$HOME/.local/share}/kio/servicemenus"
LAUNCHER="$BIN_DIR/gitlog"
MENU="$MENU_DIR/gitlog.desktop"

if [[ "${1:-}" == "--uninstall" ]]; then
    rm -f "$LAUNCHER" "$MENU"
    echo "Removed $LAUNCHER and $MENU"
    exit 0
fi

python3 -c "import PyQt6.QtWidgets" 2>/dev/null || {
    echo "PyQt6 is missing. Install it with:  sudo apt install python3-pyqt6" >&2
    exit 1
}

mkdir -p "$BIN_DIR" "$MENU_DIR"

cat > "$LAUNCHER" <<EOF
#!/bin/sh
exec python3 "$SRC/bin/gitlog" "\$@"
EOF
chmod +x "$LAUNCHER"

sed "s|@LAUNCHER@|$LAUNCHER|g" "$SRC/servicemenu/gitlog.desktop.in" > "$MENU"
chmod +x "$MENU"   # Plasma ignores non-executable service menus in the home folder

echo "Installed:"
echo "  $LAUNCHER"
echo "  $MENU"
echo "Right-click a file or folder in Dolphin → Git → Commit…"
echo "(If it doesn't show up, restart Dolphin.)"

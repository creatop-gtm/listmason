#!/bin/bash
# Makes the one-click ListMason app (/Applications/ListMason.app, beside the Mac's other apps) for this copy of ListMason.
# Falls back to ~/Applications when /Applications cannot be written to (a Mac user without admin rights).
# Usage: scripts/install-app.sh [TABLES_FOLDER]
# The tables folder defaults to listmason-runs beside this repository, and is made if missing.
# Set APP_PATH to build the app somewhere else (for a test).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
RUNS="${1:-$(dirname "$REPO")/listmason-runs}"
if [ -n "${APP_PATH:-}" ]; then APP="$APP_PATH"
elif [ -w /Applications ]; then APP="/Applications/ListMason.app"
else APP="$HOME/Applications/ListMason.app"; fi
PY="$(command -v python3.11 || true)"
if [ -z "$PY" ]; then echo "python3.11 not found. Install it with: brew install python@3.11" >&2; exit 1; fi
mkdir -p "$RUNS" "$(dirname "$APP")" "$HOME/.listmason"
RUNS="$(cd "$RUNS" && pwd)"
case "$REPO$RUNS$PY" in *\"*|*\\*) echo "paths with quotes or backslashes are not supported" >&2; exit 1;; esac
TMP="$(mktemp -d)"
cat > "$TMP/ListMason.applescript" <<EOF
-- Opens ListMason: starts its server in the background if it is not running (or is out of date), then opens the browser.
-- The work is handed to a detached shell, because a server started directly from this app stops when the app quits.
-- Made by scripts/install-app.sh; run it again if this copy of ListMason or its tables folder moves.
set repoDir to "$REPO"
set runsDir to "$RUNS"
set logFile to (POSIX path of (path to home folder)) & ".listmason/launcher.log"
do shell script "mkdir -p ~/.listmason; cd " & quoted form of repoDir & " && nohup $PY -m listmason app " & quoted form of runsDir & " >> " & quoted form of logFile & " 2>&1 < /dev/null &"
EOF
rm -rf "$APP"
osacompile -o "$APP" "$TMP/ListMason.applescript"
# ListMason's icon, then a fresh local signature, since changing the bundle breaks the one osacompile made.
cp "$REPO/scripts/ListMason.icns" "$APP/Contents/Resources/applet.icns"
# osacompile also names an icon in an asset catalogue, which the Mac prefers; drop it so applet.icns is used.
rm -f "$APP/Contents/Resources/Assets.car"
plutil -remove CFBundleIconName "$APP/Contents/Info.plist" >/dev/null 2>&1 || true
# A name of its own for the Mac's privacy settings: without one, a "Don't Allow" cannot be undone there. The text is what the Mac shows when it asks.
plutil -replace CFBundleIdentifier -string "dev.listmason.app" "$APP/Contents/Info.plist"
plutil -replace NSDesktopFolderUsageDescription -string "Click Allow. ListMason and your tables are in a folder on your Desktop, and it cannot start without them." "$APP/Contents/Info.plist"
plutil -replace NSDocumentsFolderUsageDescription -string "Click Allow. ListMason and your tables are in your Documents folder, and it cannot start without them." "$APP/Contents/Info.plist"
plutil -replace NSDownloadsFolderUsageDescription -string "Click Allow. ListMason and your tables are in your Downloads folder, and it cannot start without them." "$APP/Contents/Info.plist"
codesign --force --sign - "$APP" >/dev/null 2>&1 || true
touch "$APP"
rm -rf "$TMP"
echo "Made $APP"
# A copy this script made in the Mac's other Applications folder would show up twice in Raycast and Spotlight, and open old code.
if [ -z "${APP_PATH:-}" ]; then
  for OLD in "/Applications/ListMason.app" "$HOME/Applications/ListMason.app"; do
    if [ "$OLD" != "$APP" ] && [ -d "$OLD" ] && osadecompile "$OLD" 2>/dev/null | grep -q "Made by scripts/install-app.sh"; then
      if mv "$OLD" "$HOME/.Trash/ListMason old $(date +%Y-%m-%d-%H%M%S).app" 2>/dev/null; then echo "  moved an older copy to the Trash: $OLD"; else echo "  an older copy is still here, move it to the Trash by hand: $OLD"; fi
    fi
  done
fi
echo "  code:   $REPO"
echo "  tables: $RUNS"
echo "  python: $PY"
echo "The first time it opens, the Mac asks to let ListMason into the folder it is in. Click Allow, or it cannot start."

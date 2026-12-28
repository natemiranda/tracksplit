#!/bin/bash
# Builds "Tracksplit.app" in this folder. Drag it to your Dock.
# Run once:  bash make-launcher.sh
# Re-run it if you move this folder or reinstall Python.

set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
PY="$(command -v python3)"
if [ -z "$PY" ]; then echo "python3 not found on PATH"; exit 1; fi

mkdir -p "$DIR/data"

# The app window needs pywebview. Without it, Tracksplit opens in your browser.
if ! "$PY" -c "import webview" 2>/dev/null; then
  echo "Installing pywebview for the app window..."
  "$PY" -m pip install --break-system-packages -r "$DIR/requirements.txt" \
    || echo "Couldn't install pywebview. Tracksplit will open in your browser instead."
fi

# The launcher starts the server in the background (or brings the window forward
# if it's already running). Output goes to data/tracksplit.log.
osacompile -o "$DIR/Tracksplit.app" -e "do shell script \"cd \" & quoted form of \"$DIR/src\" & \" && nohup \" & quoted form of \"$PY\" & \" app.py >> \" & quoted form of \"$DIR/data/tracksplit.log\" & \" 2>&1 &\""

# Use our icon instead of the default script icon, then re-sign (editing the app
# breaks its signature, and macOS may refuse to open it unsigned).
APP="$DIR/Tracksplit.app"
if [ -f "$DIR/assets/Tracksplit.icns" ]; then
  cp "$DIR/assets/Tracksplit.icns" "$APP/Contents/Resources/applet.icns"
  rm -f "$APP/Contents/Resources/Assets.car"
  /usr/libexec/PlistBuddy -c "Delete :CFBundleIconName" "$APP/Contents/Info.plist" 2>/dev/null || true
  codesign --force --deep --sign - "$APP" 2>/dev/null || true
  touch "$APP"
fi

echo "Made: $DIR/Tracksplit.app"
echo "Python: $PY"
echo "Drag it to your Dock. If macOS blocks it the first time, right-click it and choose Open."

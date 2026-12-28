"""Tracksplit: local page server.

Run:  python3 src/app.py
Serves web/page.html on http://127.0.0.1:8765 and shows it in its own window
(needs pywebview). Without pywebview, or with --browser, it opens your browser.
All the cutting logic lives in engine.py; this file only passes requests to it.
"""

import json
import os
import subprocess
import sys
import threading
import urllib.request
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import atexit

import download
import engine

HOST, PORT = "127.0.0.1", 8765
HERE = os.path.dirname(os.path.abspath(__file__))      # .../tracksplit/src
ROOT = os.path.dirname(HERE)                           # .../tracksplit
PAGE = os.path.join(ROOT, "web", "page.html")
DATA_DIR = os.path.join(ROOT, "data")                  # settings, log, window storage
ICON = os.path.join(ROOT, "assets", "Tracksplit.icns")
URL = f"http://{HOST}:{PORT}/"
APP_ID = "tracksplit"
# The shared sets folder. The Download tab saves sets here and Choose File opens
# here. Pick it with the Choose Folder button; the choice is remembered in
# settings.json. This is only the default for a first run.
DEFAULT_SETS_DIR = os.path.expanduser("~/Documents/tracks/sets")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
_cut_lock = threading.Lock()


def load_sets_dir():
    try:
        with open(SETTINGS_FILE) as f:
            saved = json.load(f).get("sets_dir")
        if saved and os.path.isdir(saved):
            return saved
    except (OSError, ValueError, AttributeError):
        pass
    return DEFAULT_SETS_DIR


def save_sets_dir(path):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(SETTINGS_FILE, "w") as f:
        json.dump({"sets_dir": path}, f, indent=2)


SETS_DIR = load_sets_dir()


def clean_path(p):
    return os.path.expanduser((p or "").strip())


def check_source(path):
    if not path:
        raise ValueError("Choose the set file first.")
    if not os.path.isfile(path):
        raise ValueError(f"No file at: {path}")


def build_rows(data):
    path = clean_path(data.get("path"))
    check_source(path)
    tracks = engine.parse_tracklist(data.get("text", ""))
    if not tracks:
        raise ValueError("Didn't find any timestamps in the tracklist.")
    try:
        offset = float(data.get("offset") or 0)
    except ValueError:
        raise ValueError("Offset must be a number of seconds, like 3 or -2.5.")
    duration = engine.probe_duration(path)
    rows = engine.plan(tracks, duration, offset, data.get("skip") or [])
    return path, duration, rows


def choose_file():
    if sys.platform != "darwin":
        raise ValueError("The file picker only works on a Mac.")
    # The folder is passed as an argument, so its name never needs escaping.
    start = SETS_DIR if os.path.isdir(SETS_DIR) else os.path.expanduser("~")
    lines = [
        "on run argv",
        'return POSIX path of (choose file with prompt "Choose the set file" '
        'of type {"public.movie", "public.audio"} '
        "default location (POSIX file (item 1 of argv)))",
        "end run",
    ]
    cmd = ["osascript"]
    for line in lines:
        cmd += ["-e", line]
    res = subprocess.run(cmd + [start], capture_output=True, text=True)
    if res.returncode != 0:
        return None  # user cancelled
    return res.stdout.strip()


def choose_folder():
    """Open the Finder folder picker. Returns the folder, or None if cancelled."""
    if sys.platform != "darwin":
        raise ValueError("The folder picker only works on a Mac.")
    start = SETS_DIR if os.path.isdir(SETS_DIR) else os.path.expanduser("~")
    lines = [
        "on run argv",
        'return POSIX path of (choose folder with prompt "Choose the sets folder" '
        "default location (POSIX file (item 1 of argv)))",
        "end run",
    ]
    cmd = ["osascript"]
    for line in lines:
        cmd += ["-e", line]
    res = subprocess.run(cmd + [start], capture_output=True, text=True)
    if res.returncode != 0:
        return None  # user cancelled
    path = res.stdout.strip()
    return path.rstrip("/") or "/"


def reveal(folder):
    if sys.platform == "darwin":
        subprocess.run(["open", folder])


class Handler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass  # keep the terminal for progress lines

    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def _local_only(self):
        # Refuse requests that didn't come from our own page (other sites or
        # DNS rebinding can't set these to match).
        host = self.headers.get("Host", "")
        ok_host = host in (f"{HOST}:{PORT}", f"localhost:{PORT}")
        ok_type = self.command == "GET" or \
            self.headers.get("Content-Type", "").startswith("application/json")
        if not (ok_host and ok_type):
            self._send(403, {"error": "forbidden"})
            return False
        return True

    def do_GET(self):
        if not self._local_only():
            return
        if self.path in ("/", "/index.html"):
            with open(PAGE, "rb") as f:
                self._send(200, f.read(), "text/html; charset=utf-8")
        elif self.path == "/api/ping":
            self._send(200, {"app": APP_ID})
        elif self.path == "/api/config":
            self._send(200, {"sets_dir": SETS_DIR})
        elif self.path == "/api/tools":
            self._send(200, download.check_tools())
        elif self.path == "/api/download/status":
            self._send(200, download.DOWNLOAD.snapshot())
        elif self.path == "/api/update/status":
            self._send(200, download.UPDATE.snapshot())
        else:
            self._send(404, {"error": "not found"})

    def do_POST(self):
        global SETS_DIR
        if not self._local_only():
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            data = json.loads(self.rfile.read(length) or b"{}")
            if self.path == "/api/parse":
                path, duration, rows = build_rows(data)
                cover = engine.find_cover(path)
                self._send(200, {"path": path, "duration": duration, "rows": rows,
                                 "cover": os.path.basename(cover) if cover else None,
                                 "folder": engine.output_folder(
                                     path, data.get("album", ""))})
            elif self.path == "/api/cut":
                if not _cut_lock.acquire(blocking=False):
                    raise ValueError("Already cutting a set. Wait for it to finish.")
                try:
                    path, _, rows = build_rows(data)
                    print(f"\nCutting {os.path.basename(path)}")
                    folder, files = engine.cut(path, rows, data.get("album", ""))
                    print(f"Done: {len(files)} tracks in {folder}\n")
                    reveal(folder)
                finally:
                    _cut_lock.release()
                self._send(200, {"folder": folder,
                                 "files": [os.path.basename(f) for f in files]})
            elif self.path == "/api/choose":
                self._send(200, {"path": choose_file()})
            elif self.path == "/api/download/start":
                download.start_download(data.get("url"), SETS_DIR,
                                        data.get("album", ""), bool(data.get("thumb", True)))
                self._send(200, download.DOWNLOAD.snapshot())
            elif self.path == "/api/download/cancel":
                download.DOWNLOAD.cancel()
                self._send(200, download.DOWNLOAD.snapshot())
            elif self.path == "/api/update/start":
                download.start_update()
                self._send(200, download.UPDATE.snapshot())
            elif self.path == "/api/focus":
                focus_window()
                self._send(200, {})
            elif self.path == "/api/copy":
                # Fallback for windows where the page can't write the clipboard.
                if sys.platform != "darwin":
                    raise ValueError("Copy only works on a Mac.")
                subprocess.run(["pbcopy"], input=(data.get("text") or "").encode(),
                               check=True)
                self._send(200, {})
            elif self.path == "/api/choose-folder":
                folder = choose_folder()
                if folder:
                    SETS_DIR = folder
                    save_sets_dir(folder)
                self._send(200, {"sets_dir": SETS_DIR})
            else:
                self._send(404, {"error": "not found"})
        except Exception as e:  # report every failure to the page
            print(f"Error: {e}")
            self._send(400, {"error": str(e)})


_window = None  # the native window, once there is one


def already_running():
    try:
        with urllib.request.urlopen(URL + "api/ping", timeout=1) as r:
            return json.load(r).get("app") == APP_ID
    except Exception:
        return False


def focus_running():
    """Ask the copy that's already running to bring its window forward."""
    try:
        req = urllib.request.Request(
            URL + "api/focus", data=b"{}",
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=2).read()
        return True
    except Exception:
        return False


def _on_main_thread(fn):
    try:
        from PyObjCTools import AppHelper
        AppHelper.callAfter(fn)
    except Exception:
        pass


def focus_window():
    def go():
        try:
            if _window is not None:
                _window.show()
            from AppKit import NSApplication
            NSApplication.sharedApplication().activateIgnoringOtherApps_(True)
        except Exception:
            pass
    _on_main_thread(go)


def set_dock_icon():
    def go():
        try:
            from AppKit import NSApplication, NSImage
            img = NSImage.alloc().initWithContentsOfFile_(ICON)
            if img:
                NSApplication.sharedApplication().setApplicationIconImage_(img)
        except Exception:
            pass
    _on_main_thread(go)


def run_native(server):
    """Show the page in its own window. Closing the window quits the app."""
    global _window
    import webview
    threading.Thread(target=server.serve_forever, daemon=True).start()
    _window = webview.create_window("Tracksplit", URL, width=1040, height=820,
                                    min_size=(760, 560))

    def on_closing():
        if _cut_lock.locked() or download.DOWNLOAD.running():
            try:
                return _window.create_confirmation_dialog(
                    "Tracksplit", "A set is still being cut or downloaded. Quit anyway?")
            except Exception:
                return True
        return True

    _window.events.closing += on_closing
    try:
        # Keep the page's saved state (last tab) between runs.
        webview.start(set_dock_icon, private_mode=False,
                      storage_path=os.path.join(DATA_DIR, "webview"))
    except TypeError:  # older pywebview without those options
        webview.start(set_dock_icon)
    server.shutdown()


def main():
    if already_running():
        if not focus_running():
            webbrowser.open(URL)
        return
    try:
        engine.find_tool("ffmpeg")
        engine.find_tool("ffprobe")
    except RuntimeError as e:
        print(e)
        sys.exit(1)
    try:
        server = ThreadingHTTPServer((HOST, PORT), Handler)
    except OSError:
        print(f"Port {PORT} is busy, probably an older version still running. "
              f"Stop it with: kill $(lsof -ti tcp:{PORT})")
        sys.exit(1)

    atexit.register(download.stop_all)  # don't leave yt-dlp running after quit
    native = "--browser" not in sys.argv
    if native:
        try:
            import webview  # noqa: F401
        except ImportError:
            print("pywebview isn't installed, so opening in your browser instead. "
                  "For the app window: python3 -m pip install --break-system-packages pywebview")
            native = False

    print(f"Tracksplit running at {URL}  (Ctrl+C to stop)")
    if native:
        run_native(server)
        print("Window closed. Stopped.")
        return
    if "--no-browser" not in sys.argv:
        webbrowser.open(URL)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()

"""Tracksplit downloads: runs yt-dlp (and its updater) as background jobs.

No web code lives here. app.py starts a job, then the page polls snapshot()
for progress. Tools are looked up in the usual Mac install spots because a
Dock launcher starts without Homebrew on PATH.
"""

import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading

import engine

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")
# [download]  12.3% of  50.00MiB at  2.00MiB/s ETA 00:25
_PROGRESS = re.compile(
    r"\[download\]\s+(\d+(?:\.\d+)?)%"
    r"(?:\s+of\s+~?\s*(\S+))?(?:\s+at\s+(\S+))?(?:\s+ETA\s+(\S+))?")

HINTS = {
    "yt-dlp": "Use the Install yt-dlp button below.",
    "ffmpeg": "brew install ffmpeg",
    "ffprobe": "brew install ffmpeg",
    "deno": "brew install deno",
}
# deno is optional, but YouTube downloads often fail without it.
REQUIRED = {"yt-dlp": True, "ffmpeg": True, "ffprobe": True, "deno": False}


# ---- Finding tools -----------------------------------------------------------

def _extra_bin_dirs():
    home = os.path.expanduser("~")
    dirs = ["/opt/homebrew/bin", "/usr/local/bin", os.path.join(home, ".local", "bin")]
    dirs += sorted(glob.glob(os.path.join(home, "Library", "Python", "*", "bin")),
                   reverse=True)
    dirs += sorted(glob.glob("/Library/Frameworks/Python.framework/Versions/*/bin"),
                   reverse=True)
    for p in (sys.executable, os.path.realpath(sys.executable)):
        dirs.append(os.path.dirname(p))
    out = []
    for d in dirs:
        if d and d not in out and os.path.isdir(d):
            out.append(d)
    return out


def tool_env():
    """Environment for child processes: the user's PATH plus the usual spots."""
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join([env.get("PATH", "")] + _extra_bin_dirs())
    env["PYTHONUNBUFFERED"] = "1"
    return env


def find_tool(name):
    return shutil.which(name, path=tool_env()["PATH"])


def check_tools():
    tools = []
    for name in ("yt-dlp", "ffmpeg", "ffprobe", "deno"):
        path = find_tool(name)
        version = ""
        if path and name == "yt-dlp":
            try:
                res = subprocess.run([path, "--version"], capture_output=True,
                                     text=True, timeout=8, env=tool_env())
                version = res.stdout.strip()
            except Exception:
                pass
        tools.append({"name": name, "ok": bool(path), "path": path or "",
                      "version": version, "required": REQUIRED[name],
                      "hint": HINTS[name]})
    return {"tools": tools}


# ---- Background jobs ---------------------------------------------------------

class Job:
    """One child process at a time, with a snapshot the page can poll."""

    def __init__(self):
        self._lock = threading.Lock()
        self._proc = None
        self._reset()

    def _reset(self):
        self.state = "idle"   # idle, running, done, error, cancelled
        self.percent = None
        self.speed = ""
        self.eta = ""
        self.stage = ""
        self.file = ""
        self.message = ""
        self.error = ""
        self.log = []
        self._cancelled = False

    def running(self):
        return self.state == "running"

    def snapshot(self):
        with self._lock:
            return {"state": self.state, "percent": self.percent,
                    "speed": self.speed, "eta": self.eta, "stage": self.stage,
                    "file": self.file, "message": self.message,
                    "error": self.error}

    def start(self, argv, finish=None):
        with self._lock:
            if self.state == "running":
                raise ValueError("Already running. Wait for it to finish.")
            self._reset()
            self.state = "running"
        try:
            proc = subprocess.Popen(
                argv, env=tool_env(), stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                text=True, bufsize=1, errors="replace", start_new_session=True)
        except OSError as e:
            with self._lock:
                self.state = "error"
                self.error = str(e)
            if finish:
                finish(self)
            return
        self._proc = proc
        threading.Thread(target=self._pump, args=(proc, finish), daemon=True).start()

    def cancel(self):
        with self._lock:
            if self.state != "running" or not self._proc:
                return
            self._cancelled = True
            try:
                os.killpg(os.getpgid(self._proc.pid), signal.SIGTERM)
            except OSError:
                pass

    def _pump(self, proc, finish):
        for raw in proc.stdout:
            self._line(_ANSI.sub("", raw).rstrip())
        rc = proc.wait()
        with self._lock:
            if self._cancelled:
                self.state = "cancelled"
            elif rc == 0:
                self.state = "done"
                self.percent = 100.0
            else:
                self.state = "error"
                self.error = self._error_text()
        if finish:
            finish(self)

    def _line(self, line):
        if not line.strip():
            return
        with self._lock:
            self.log.append(line)
            del self.log[:-80]
            m = _PROGRESS.match(line)
            if m:
                self.percent = float(m.group(1))
                if m.group(3):
                    self.speed = m.group(3)
                self.eta = m.group(4) or ""
                self.stage = "Downloading"
            else:
                self.stage = line[:90]

    def _error_text(self):
        errs = [l for l in self.log if "ERROR" in l]
        text = (errs[-1] if errs else (self.log[-1] if self.log else "It failed."))
        text = text.replace("ERROR:", "").strip()
        blob = "\n".join(self.log).lower()
        if any(k in blob for k in ("sign in to confirm", "challenge", "http error 403",
                                   "javascript runtime")):
            text += ("\nTry Update yt-dlp below, and make sure deno is installed "
                     "(brew install deno).")
        if "ffmpeg" in blob and ("not found" in blob or "ffprobe" in blob):
            text += "\nInstall ffmpeg: brew install ffmpeg"
        return text


DOWNLOAD = Job()
UPDATE = Job()


def stop_all():
    DOWNLOAD.cancel()
    UPDATE.cancel()


# ---- Download ----------------------------------------------------------------

def album_part(album):
    """A folder/file name for the album, safe for the filesystem and for the
    % templates yt-dlp reads. Empty means use the video title."""
    name = engine._safe_part(album or "").lstrip(".")
    return name.replace("%", "%%")


def start_download(link, folder, album="", thumb=True):
    if UPDATE.running():
        raise ValueError("Wait for the yt-dlp update to finish.")
    link = (link or "").strip()
    if not re.match(r"https?://[^\s]+$", link):
        raise ValueError("That doesn't look like a video link.")
    ytdlp = find_tool("yt-dlp")
    if not ytdlp:
        raise RuntimeError("yt-dlp isn't installed. Use the Install yt-dlp button below.")
    name = album_part(album) or "%(title)s"
    template = os.path.join(folder, name, name + ".%(ext)s")  # one folder per set
    fd, listing = tempfile.mkstemp(prefix="tracksplit-", suffix=".txt")
    os.close(fd)
    argv = [ytdlp, "--no-playlist", "--newline",
            "-f", "bestaudio[ext=m4a]/bestaudio"]
    if thumb:
        argv += ["--write-thumbnail", "--convert-thumbnails", "jpg"]
    # yt-dlp writes the final file path here, so we know what it saved.
    argv += ["--print-to-file", "after_move:filepath", listing,
             "-o", template, "--", link]

    def finish(job):
        try:
            with open(listing) as f:
                paths = [l.strip() for l in f if l.strip()]
            if paths and job.state == "done":
                job.file = paths[-1]
        except OSError:
            pass
        try:
            os.remove(listing)
        except OSError:
            pass

    try:
        DOWNLOAD.start(argv, finish)
    except ValueError:  # already running: don't leave the temp file behind
        finish(DOWNLOAD)
        raise


# ---- Install / update yt-dlp -------------------------------------------------

def start_update():
    if DOWNLOAD.running():
        raise ValueError("Wait for the download to finish.")
    path = find_tool("yt-dlp")
    if path and "/Cellar/" in os.path.realpath(path) and find_tool("brew"):
        argv = [find_tool("brew"), "upgrade", "yt-dlp"]  # installed with Homebrew
    else:
        argv = [sys.executable, "-m", "pip", "install", "-U",
                "--break-system-packages", "yt-dlp"]

    def finish(job):
        if job.state != "done":
            return
        blob = "\n".join(job.log)
        done = [l for l in job.log if l.startswith("Successfully installed")]
        if done:
            job.message = "Updated. " + done[-1].replace("Successfully installed", "Installed:").strip()
        elif "already" in blob.lower():
            job.message = "yt-dlp is already up to date."
        else:
            job.message = "Done."

    UPDATE.start(argv, finish)

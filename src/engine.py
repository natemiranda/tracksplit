"""Tracksplit engine.

Parses a pasted tracklist, plans the cuts, and runs ffmpeg to write tagged MP3s.
No web code lives here, so any front end (the local page, a native app, a CLI)
can call these functions directly.
"""

import os
import re
import shutil
import subprocess
import tempfile
import unicodedata

# ---- Settings (no UI for these in v1) ----------------------------------------

FADE_SECONDS = 1.0          # fade in and out on every track
FADE_MAX_FRACTION = 0.1     # never let a fade take more than 10% of a short clip
MP3_QUALITY = "2"           # libmp3lame VBR -q:a 2, roughly 190 kbps
ALBUM_ARTIST = "Various Artists"
MAX_NAME_CHARS = 120        # trim very long artist/title parts in filenames
COVER_EXTS = (".jpg", ".jpeg", ".png", ".webp")  # cover art next to the set file
COVER_MAX_PX = 1000         # cropped cover is scaled down if bigger than this

# ---- Finding ffmpeg -----------------------------------------------------------
# A Dock launcher starts without Homebrew on PATH, so check the usual spots too.

_EXTRA_BIN_DIRS = ["/opt/homebrew/bin", "/usr/local/bin"]


def find_tool(name):
    found = shutil.which(name)
    if found:
        return found
    for d in _EXTRA_BIN_DIRS:
        p = os.path.join(d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK):
            return p
    raise RuntimeError(
        f"Couldn't find {name}. Install it with: brew install ffmpeg"
    )


# ---- Parsing ------------------------------------------------------------------

# A timestamp written as a markdown link: [1:02:03](https://...)
_LINKED_TS = re.compile(r"\[\s*((?:\d{1,2}:)?\d{1,2}:\d{2})\s*\]\([^)]*\)")
# A bare timestamp, not glued to other digits or colons.
_BARE_TS = re.compile(r"(?<![\d:])((?:\d{1,2}:)?\d{1,2}:\d{2})(?![\d:])")
# A timestamp at the start of a line, allowing bullets, numbers and brackets.
_LINE_TS = re.compile(
    r"^[ \t]*(?:\d{1,3}[.)][ \t]*)?[-*•·\[(]*[ \t]*((?:\d{1,2}:)?\d{1,2}:\d{2})[\])]*",
    re.MULTILINE,
)
# Leftover markdown links in names: keep the label, drop the URL.
_MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
_URL = re.compile(r"https?://\S+")


def ts_to_seconds(ts):
    parts = [int(p) for p in ts.split(":")]
    if len(parts) == 2:
        m, s = parts
        return m * 60 + s
    h, m, s = parts
    return h * 3600 + m * 60 + s


def seconds_to_ts(sec):
    sec = max(0, int(round(sec)))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def _clean_name(raw):
    s = _MD_LINK.sub(r"\1", raw)
    s = _URL.sub("", s)
    s = s.replace("​", "")
    # Separator junk people put between entries: bullets, pipes, leading dashes.
    s = re.sub(r"\s+", " ", s).strip()
    s = s.strip(" |•·-–—:;,")
    return s.strip()


def _split_artist_title(name):
    for sep in (" - ", " – ", " — "):
        if sep in name:
            artist, title = name.split(sep, 1)
            return artist.strip(), title.strip()
    return "", name


def parse_tracklist(text):
    """Return a list of {start, artist, title} in time order.

    If the paste has [m:ss](link) entries, only those count as boundaries, so a
    stray time inside a title can't create a phantom track. Otherwise any bare
    m:ss or h:mm:ss counts.
    """
    line_mode = False
    matches = list(_LINKED_TS.finditer(text))
    if not matches:
        # One entry per line: only a timestamp at the start of a line counts.
        matches = list(_LINE_TS.finditer(text))
        line_mode = len(matches) >= 2
        if not line_mode:
            matches = list(_BARE_TS.finditer(text))

    tracks = []
    for i, m in enumerate(matches):
        name_end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        # A name ends at the end of its line, unless that leaves it empty
        # (timestamp on its own line with the name below it).
        span = text[m.end():name_end]
        first_line = span.split("\n", 1)[0]
        name = _clean_name(first_line) or _clean_name(span)
        artist, title = _split_artist_title(name)
        if not title:
            title = f"Track {i + 1}"
        tracks.append({
            "start": ts_to_seconds(m.group(1)),
            "artist": artist,
            "title": title,
        })

    tracks.sort(key=lambda t: t["start"])
    # Drop exact duplicate start times (keep the first).
    deduped = []
    for t in tracks:
        if deduped and deduped[-1]["start"] == t["start"]:
            continue
        deduped.append(t)
    return deduped


# ---- Planning -----------------------------------------------------------------

def probe_duration(path):
    out = subprocess.run(
        [find_tool("ffprobe"), "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", path],
        capture_output=True, text=True,
    )
    if out.returncode != 0 or not out.stdout.strip():
        raise RuntimeError(f"ffprobe couldn't read the file: {out.stderr.strip()}")
    return float(out.stdout.strip())


def plan(tracks, duration, offset=0.0, skip=()):
    """Turn parsed tracks into rows with start/end, applying the offset.

    Positive offset shifts every timestamp later. Each track ends where the next
    one starts (skipped or not); the last ends at the file's duration. Kept
    tracks are renumbered with no gaps.
    """
    skip = set(skip)
    rows = []
    for i, t in enumerate(tracks):
        start = max(0.0, t["start"] + offset)
        if i + 1 < len(tracks):
            end = max(0.0, tracks[i + 1]["start"] + offset)
        else:
            end = duration
        start, end = min(start, duration), min(end, duration)
        rows.append({
            "index": i,
            "start": start,
            "end": end,
            "length": max(0.0, end - start),
            "artist": t["artist"],
            "title": t["title"],
            "skip": i in skip or end - start < 1.0,
            "empty": end - start < 1.0,
        })
    kept = [r for r in rows if not r["skip"]]
    for n, r in enumerate(kept, 1):
        r["number"] = n
        r["total"] = len(kept)
        r["filename"] = output_filename(n, r["artist"], r["title"])
    return rows


# ---- Filenames ----------------------------------------------------------------

def _safe_part(s):
    s = unicodedata.normalize("NFC", s)
    s = s.replace("/", "-").replace(":", "-")
    s = re.sub(r'[\\?*"<>|\x00-\x1f]', "", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    if len(s) > MAX_NAME_CHARS:
        s = s[:MAX_NAME_CHARS].rstrip(" .") + "…"
    return s


def output_filename(number, artist, title):
    parts = [f"{number:02d}"]
    if artist:
        parts.append(_safe_part(artist))
    parts.append(_safe_part(title) or "Untitled")
    return " - ".join(parts) + ".mp3"


def output_folder(source_path, album):
    parent = os.path.dirname(os.path.abspath(source_path))
    base = _safe_part(album) or os.path.splitext(os.path.basename(source_path))[0]
    folder = os.path.join(parent, base)
    n = 2
    while os.path.exists(folder):
        folder = os.path.join(parent, f"{base} ({n})")
        n += 1
    return folder


# ---- Cover art ----------------------------------------------------------------

def find_cover(source_path):
    """Return the image saved next to the set with the same name, if any.

    yt-dlp's --write-thumbnail saves "Set Name.jpg" beside "Set Name.m4a".
    """
    stem = os.path.splitext(os.path.abspath(source_path))[0]
    for ext in COVER_EXTS:
        for candidate in (stem + ext, stem + ext.upper()):
            if os.path.isfile(candidate):
                return candidate
    # Fallback: if the set's folder holds exactly one image, use it. With one
    # set per folder that can only be its thumbnail. Two or more is ambiguous,
    # so no guess.
    folder = os.path.dirname(stem)
    images = [os.path.join(folder, f) for f in os.listdir(folder)
              if f.lower().endswith(COVER_EXTS) and not f.startswith(".")
              and os.path.isfile(os.path.join(folder, f))]
    return images[0] if len(images) == 1 else None


def make_square_cover(image_path, dest_path):
    """Center-crop the image to a square JPEG (done once per set)."""
    vf = (f"crop='min(iw,ih)':'min(iw,ih)',"
          f"scale='min({COVER_MAX_PX},iw)':-2")
    res = subprocess.run(
        [find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
         "-i", image_path, "-frames:v", "1", "-vf", vf, "-q:v", "2", dest_path],
        capture_output=True, text=True,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Couldn't read the cover image: {res.stderr.strip()}")
    return dest_path


# ---- Cutting ------------------------------------------------------------------

def _fade_filter(length):
    fade = min(FADE_SECONDS, length * FADE_MAX_FRACTION)
    if fade < 0.05:
        return None
    out_start = max(0.0, length - fade)
    return f"afade=t=in:st=0:d={fade:.3f},afade=t=out:st={out_start:.3f}:d={fade:.3f}"


def ffmpeg_command(source, row, album, dest_path, cover=None):
    length = row["end"] - row["start"]
    cmd = [
        find_tool("ffmpeg"), "-hide_banner", "-loglevel", "error", "-y",
        "-ss", f"{row['start']:.3f}", "-t", f"{length:.3f}", "-i", source,
    ]
    if cover:
        cmd += ["-i", cover]
    cmd += ["-map", "0:a:0", "-map_metadata", "-1"]
    if cover:
        cmd += ["-map", "1:v:0", "-c:v", "copy", "-disposition:v", "attached_pic",
                "-metadata:s:v", "title=Album cover",
                "-metadata:s:v", "comment=Cover (front)"]
    fade = _fade_filter(length)
    if fade:
        cmd += ["-af", fade]
    cmd += [
        "-c:a", "libmp3lame", "-q:a", MP3_QUALITY,
        "-id3v2_version", "3", "-write_id3v1", "1",
        "-metadata", f"title={row['title']}",
        "-metadata", f"track={row['number']}/{row['total']}",
        "-metadata", f"album={album}",
        # Album artist is what keeps different-artist tracks grouped as one
        # album. (ffmpeg only writes a real compilation flag in ID3v2.4.)
        "-metadata", f"album_artist={ALBUM_ARTIST}",
    ]
    if row["artist"]:
        cmd += ["-metadata", f"artist={row['artist']}"]
    cmd.append(dest_path)
    return cmd


def cut(source, rows, album, log=print):
    """Write every kept row as an MP3. Returns (folder, list of written paths)."""
    kept = [r for r in rows if not r["skip"]]
    if not kept:
        raise RuntimeError("Nothing to cut: every track is skipped.")
    album = album.strip() or os.path.splitext(os.path.basename(source))[0]
    folder = output_folder(source, album)
    with tempfile.TemporaryDirectory() as tmp:
        cover = None
        found = find_cover(source)
        if found:
            cover = make_square_cover(found, os.path.join(tmp, "cover.jpg"))
            log(f"Cover art: {os.path.basename(found)} (center square crop)")
        os.makedirs(folder)
        written = []
        for r in kept:
            dest = os.path.join(folder, r["filename"])
            log(f"[{r['number']}/{r['total']}] {r['filename']}")
            res = subprocess.run(ffmpeg_command(source, r, album, dest, cover),
                                 capture_output=True, text=True)
            if res.returncode != 0:
                raise RuntimeError(
                    f"ffmpeg failed on {r['filename']}: {res.stderr.strip()}")
            written.append(dest)
    return folder, written

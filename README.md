# Tracksplit

A small Mac app I use to cut long mixes into tagged tracks. Only use it with audio you have the right to use.

Splits a long DJ set into tagged MP3s using a pasted tracklist, with the video
thumbnail as cover art. It runs in its own app window; closing the window quits it.

## Setup (once)

1. Install the tools: `brew install ffmpeg deno`. (yt-dlp installs from inside the app, see below.
   deno is optional but YouTube downloads often fail without it.)
2. Keep this folder somewhere permanent.
3. Dock launcher: in Terminal, `cd` into the folder and run `bash make-launcher.sh`.
   It also installs pywebview (the app window). Without it, Tracksplit opens in your
   browser instead. Drag `Tracksplit.app` to your Dock. If macOS blocks it the first time,
   right-click it and choose Open.

## Workflow

**Sets folder (top of the page)**

Click **Choose Folder…** and pick a folder in Finder. Both tabs follow it: Download
saves there and Choose File opens there. The choice is remembered in `data/settings.json`.

**Download tab**

1. Paste the video link straight from the address bar (playlist junk is removed for you).
2. Optionally type an album name. It names the set's folder and files, so Split uses
   it as the album automatically. Left blank, the video title is used.
3. Click **Download**. A progress bar shows speed and time left; **Cancel** stops it.
   It saves `Set Name.m4a` and `Set Name.jpg` (the thumbnail) in a folder named after
   the set, inside your sets folder.
4. When it finishes, the app switches to Split with the file already chosen.

Prefer Terminal? Under "Run it in Terminal instead" there's the same command to copy.

The page warns at the top if yt-dlp, ffmpeg or deno can't be found.
Closing the window cancels a download in progress (it asks first).

**Split tab**

1. **Choose File…** opens in your sets folder. Pick the `.m4a`.
2. Paste the track timestamps.
3. Check the preview. It says whether cover art was found. Tick Skip on anything you
   don't want; clips under a minute show their length in orange.
4. If cuts land a few seconds off, set the offset (positive = later).
5. **Cut tracks.** The output folder opens in Finder when it's done.

The album is the set's file name. Output goes in a new folder next to the set, named after it. An existing
folder is never overwritten; you get `Album (2)` instead.

## What it writes

- `01 - Artist - Title.mp3`, VBR around 190 kbps, 1 second fade in and out
  (shorter on short clips).
- ID3v2.3 tags: artist, title, track N/total, album, album artist "Various Artists".
- Cover art: the image next to the set with the same name (`.jpg`, `.png` or `.webp`),
  or else the only image in the set's folder, center-cropped to a square. No image
  (or several unmatched ones), no cover; nothing fails.
- Anything before the first timestamp is discarded.

## Settings

- Fade length, quality, album artist and cover size: constants at the top of `src/engine.py`.
- Sets folder: use the Choose Folder button. `DEFAULT_SETS_DIR` in `src/app.py` is only the
  first-run default, used again if the saved folder disappears.

## Installing and updating yt-dlp

Use the **Update yt-dlp** button on the Download tab (it says **Install yt-dlp** if
it's missing). It uses pip, or `brew upgrade` if yt-dlp came from Homebrew.
If yt-dlp complains about a JavaScript runtime: `brew install deno`.

## Stopping

Close the window. If you ran `python3 src/app.py --browser` (or pywebview isn't
installed) it runs in the background instead: stop it with
`kill $(lsof -ti tcp:8765)`. Its log is `data/tracksplit.log`.

## Folder layout

- `src/app.py`: the local server and the app window. Passes requests to the engine.
- `src/engine.py`: parsing, planning, cover art, ffmpeg. No web code.
- `src/download.py`: runs yt-dlp and the updater in the background. No web code.
- `web/page.html`: the page. Restyle freely.
- `data/`: your saved settings, the log and window storage. Created as needed.
- `assets/`: the logo and the app icon (`Tracksplit.icns`, used by the launcher and the window).
- `make-launcher.sh`, `requirements.txt`, `Tracksplit.app`: the Dock launcher.

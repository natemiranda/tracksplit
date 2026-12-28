# Tracksplit

A Mac app that splits a long recording, like a DJ set, into separate tagged MP3s. I use it to cut up long mixes.

You give it one long audio file and a tracklist with timestamps. It cuts the tracks, adds a short fade, and fills in the artist, title, track number, album and cover art.

Only use it with audio you have the right to use.

## Setup

1. Install ffmpeg: `brew install ffmpeg`
2. In this folder, run `bash make-launcher.sh`
3. Drag `Tracksplit.app` to your Dock. If macOS blocks it the first time, right-click it and choose Open.

## Using it

1. Choose the audio file on the Split tab.
2. Paste the tracklist with timestamps.
3. Check the preview and skip anything you don't want. If the cuts are a few seconds off, set an offset.
4. Click Cut tracks. The folder opens when it's done.

It never overwrites a folder that's already there.

There's also a Download tab that uses yt-dlp, if you have it installed.

## Output

- Files named `01 - Artist - Title.mp3`, at about 190 kbps
- Cover art from an image next to the recording, cropped to a square

You can change the fade length, quality and cover size at the top of `src/engine.py`.

## Files

- `src/engine.py`: reads the tracklist, cuts the audio, adds the tags
- `src/app.py`: the app window and local server
- `src/download.py`: the Download tab
- `web/page.html`: the page you see in the app

Built with Python and ffmpeg.

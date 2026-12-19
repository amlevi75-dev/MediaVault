# MediaVault

A desktop app for Windows, macOS and Ubuntu. Paste a link from YouTube, X, Instagram or another
site, then save the video or just the audio.

## Start it

| System | Before the first run | Start |
|---|---|---|
| Windows 10/11 | Python 3.10 to 3.13 from python.org | Double-click `run.bat` |
| macOS | Python 3.10 or newer | `./run.sh` |
| Ubuntu 22.04+ | `sudo apt install python3-venv libxcb-cursor0` | `./run.sh` |

The first run needs internet. It installs the Python packages, then the app fetches yt-dlp, ffmpeg
and Deno from GitHub (a few hundred MB on disk). You don't install those yourself.

Windows uses the Edge WebView2 runtime, which is already on Windows 11 and up-to-date Windows 10.

## Update from an earlier version

Close the app and replace the MediaVault folder with the new one. Your history, settings and tools are
kept, because they live in the data folder listed below.

## Make a standalone app

Start the app once, then run `.venv/bin/python build.py` (Windows: `.venv\Scripts\python build.py`).
The result is in `dist`. Build on each system you want to run it on. The result isn't code-signed, so a
copy moved to another Windows or macOS computer shows a warning the first time.

## Private videos and Instagram

In Settings, choose the browser where you're signed in, then tick "Use my ... sign-in" beside the link.

- Firefox works best. On Windows, Chrome and Edge usually block this.
- If no browser works, export a `cookies.txt` file with a browser extension and choose it in Settings.
  That file works like your password, so keep it private and delete it when you're done.
- Heavy downloading while signed in can get an account restricted. Use it only when a video needs it.

## When a site stops working

Sites change often and yt-dlp follows with updates. The app checks once a day. To check now, use
Settings > Check for updates. If a new version makes things worse, "Go back" restores the previous one
and turns automatic updates off.

Copy-protected (DRM) services such as Netflix can't be downloaded.

## Where things are

| | Location |
|---|---|
| Downloads | `Downloads/MediaVault`, changeable in Settings |
| Windows data | `%LOCALAPPDATA%\MediaVault` |
| macOS data | `~/Library/Application Support/MediaVault` |
| Linux data | `~/.local/share/MediaVault` |

Delete the data folder to reset the app, including its history and tools.

## Code

| File | What it does |
|---|---|
| `mediavault/engine.py` | Runs yt-dlp: link details, queue, cancel, resume, error messages |
| `mediavault/tools.py` | Fetches, verifies and updates yt-dlp, ffmpeg and Deno |
| `mediavault/store.py` | Settings and history in SQLite |
| `mediavault/api.py` | What the window can call |
| `mediavault/web/` | The interface, plain HTML, CSS and JavaScript |

yt-dlp and Deno downloads, and ffmpeg on Windows and Linux, are checked against published checksums.
On macOS the app uses Homebrew's ffmpeg if you have it. Otherwise it fetches one whose project publishes
no checksum.

Download only what you own or have permission to save.

"""Runs yt-dlp: reading link details, and the download queue."""
import base64
import json
import os
import re
import shutil
import signal
import subprocess
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from .paths import TEMP_DIR, THUMBS_DIR, WINDOWS, child_env, popen_flags
from .tools import open_url

BROWSERS = ("firefox", "chrome", "chromium", "edge", "brave", "opera", "vivaldi", "safari")
HEIGHTS = (4320, 2160, 1440, 1080, 720, 480, 360)
INFO_MAX_AGE = 30 * 60  # media addresses inside a preview stop working after a while
AUDIO = ("mp3", "m4a", "original")
SITES = {"youtube.com": "YouTube", "youtu.be": "YouTube", "x.com": "X", "twitter.com": "X",
         "instagram.com": "Instagram"}

# (pattern, kind, what to tell the person)
ERRORS = (
    (r"DRM", "drm", "This video is copy-protected (DRM) and can't be downloaded."),
    (r"could not (find|copy).*cookies|failed to (decrypt|load).*cookies|cookies.*(database|decrypt)|DPAPI",
     "cookies", "Your browser's sign-in couldn't be read. Close the browser and retry, or use Firefox or a cookies file."),
    (r"log ?in|sign in|logged[- ]in|login|--cookies|cookies|authentication|NSFW|private|age-restricted|empty media response",
     "login", "This site wants you to be signed in."),
    (r"Unsupported URL|no (video|media)|There's no video", "unsupported", "No video was found at this link."),
    (r"not available in your (country|location)|geo.?restrict", "geo", "This video isn't available in your country."),
    (r"Video unavailable|has been removed|HTTP Error 404|does not exist", "gone", "This video was removed or the link is wrong."),
    (r"HTTP Error 429|Too Many Requests|rate.?limit", "rate", "The site is limiting requests. Wait a while, then retry."),
    (r"No space left", "disk", "The disk is full."),
    (r"Permission denied|Access is denied", "disk", "The download folder can't be written to. Choose another in Settings."),
    (r"HTTP Error 403|Signature|nsig|Requested format is not available", "outdated",
     "The site refused the download. This is often fixed by updating yt-dlp in Settings."),
    (r"getaddrinfo|Name or service|timed out|Connection (refused|reset)|Unable to connect|Network is unreachable|Failed to resolve",
     "network", "The site couldn't be reached. Check your connection, then retry."),
)


class LinkError(Exception):
    def __init__(self, message, kind="", log=""):
        super().__init__(message)
        self.kind, self.log = kind, log


def explain(log: str):
    errors = [l for l in log.splitlines() if l.startswith("ERROR")]
    text = "\n".join(errors) or log
    for pattern, kind, message in ERRORS:
        if re.search(pattern, text, re.I):
            return message, kind
    last = re.sub(r"^ERROR:\s*(\[[^\]]+\]\s*)?", "", errors[-1]) if errors else "yt-dlp stopped unexpectedly."
    return last[:300], "other"


def clean_url(text: str) -> str:
    url = text.strip()
    if "://" not in url:
        url = "https://" + url
    try:
        parts = urlsplit(url)
        ok = parts.scheme in ("http", "https") and parts.hostname and not re.search(r"[\s\x00-\x1f]", url)
        ok = ok and ("." in parts.hostname or parts.hostname == "localhost")
    except ValueError:
        ok = False
    if not ok:
        raise LinkError("That isn't a web link. Paste an address that starts with https://", "link")
    return url


def site_name(url: str) -> str:
    host = (urlsplit(url).hostname or "").removeprefix("www.").removeprefix("m.").removeprefix("mobile.")
    return SITES.get(host, SITES.get(".".join(host.split(".")[-2:]), host))


def kill_tree(proc) -> None:
    if proc.poll() is not None:
        return
    try:
        if WINDOWS:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, **popen_flags())
        else:
            os.killpg(proc.pid, signal.SIGTERM)
            try:
                proc.wait(3)
            except subprocess.TimeoutExpired:
                os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, ProcessLookupError):
        pass


def num(text):
    try:
        return float(text)
    except ValueError:
        return None


class Engine:
    def __init__(self, store, tools):
        self._store, self._tools = store, tools
        self._lock = threading.RLock()
        self._procs = {}      # job id -> process
        self._progress = {}   # job id -> live figures
        self._thumbed = set()
        self._stopping = {}   # job id -> status to leave it in
        self._probe = None
        self._found = {}      # token -> what a preview learned, reused when downloading
        self._closed = False
        self.forget()         # removals from last time can no longer be undone
        for left in TEMP_DIR.glob("probe-*"):
            shutil.rmtree(left, ignore_errors=True)

    # ---- command line ------------------------------------------------------
    def _base(self, use_login, scratch: Path) -> list:
        cmd = [self._tools.path("yt-dlp"), "--ignore-config", "--encoding", "utf-8", "--color", "never",
               "--js-runtimes", "deno:" + self._tools.path("deno"),
               "--ffmpeg-location", str(Path(self._tools.path("ffmpeg")).parent),
               "--no-playlist"]
        if use_login:
            s = self._store.settings()
            if s["login_source"] in BROWSERS:
                cmd += ["--cookies-from-browser", s["login_source"]]
            elif s["login_source"] == "file":
                # yt-dlp writes to the cookie file, so hand it a private copy.
                scratch.mkdir(parents=True, exist_ok=True)
                copy = scratch / "cookies.txt"
                try:
                    shutil.copyfile(s["login_file"], copy)
                except OSError:
                    raise LinkError("The cookies file can't be opened. Choose it again in Settings.", "cookies")
                if not WINDOWS:
                    copy.chmod(0o600)
                cmd += ["--cookies", str(copy)]
        return cmd

    def _command(self, job, scratch: Path, info: Path | None = None) -> list:
        cmd = self._base(job["use_login"], scratch)
        cmd += ["--newline", "--progress", "--no-quiet", "--windows-filenames", "--embed-metadata",
                "--concurrent-fragments", "4", "--no-mtime", "--progress-delta", "0.5",
                "--progress-template",
                "download:@DL|%(progress.status)s|%(progress.downloaded_bytes)s|%(progress.total_bytes)s|"
                "%(progress.total_bytes_estimate)s|%(progress.speed)s|%(progress.eta)s|%(info.vcodec)s|"
                "%(info.acodec)s|%(info.playlist_index)s|%(info.n_entries)s",
                "--progress-template", "postprocess:@PP|%(progress.status)s|%(progress.postprocessor)s",
                "--print", "after_move:@OK|%(filepath)s",
                "--print", "before_dl:@TI|%(title)s",
                "--print", "before_dl:@TH|%(thumbnail)s",
                "-P", "home:" + job["folder"], "-P", "temp:" + str(scratch / "parts")]
        if job["mode"] == "audio":
            cmd += ["-x", "--audio-quality", "0"]
            if job["quality"] == "mp3":
                cmd += ["-f", "ba/b", "--audio-format", "mp3", "--embed-thumbnail"]
            elif job["quality"] == "m4a":
                cmd += ["-f", "ba[ext=m4a]/ba/b", "--audio-format", "m4a", "--embed-thumbnail"]
            else:
                cmd += ["-f", "ba/b"]
            name = "%(title).150B [%(id).60B].%(ext)s"
        else:
            # Resolution first, then the codecs that play everywhere.
            res = "res" if job["quality"] == "best" else f"res:{int(job['quality'])}"
            cmd += ["-f", "bv*+ba/b", "-S", f"{res},fps,vcodec:h264,acodec:aac", "--merge-output-format", "mp4/mkv"]
            name = "%(title).150B [%(id).60B]%(resolution& {}|)s.%(ext)s"
        if job["count"] > 1:  # playlists, channels and multi-video posts get their own folder
            name = "%(playlist_title,playlist_id|Playlist).100B/%(playlist_index)03d " + name
        cmd += ["-o", name]
        return cmd + (["--load-info-json", str(info)] if info else ["--", job["url"]])

    # ---- reading a link ----------------------------------------------------
    def probe(self, text: str, use_login: bool) -> dict:
        url = clean_url(text)
        scratch = TEMP_DIR / f"probe-{uuid.uuid4().hex}"  # never shared: it may hold cookies
        cmd = self._base(use_login, scratch) + ["-J", "--flat-playlist", "--", url]
        with self._lock:
            if self._probe:
                kill_tree(self._probe)
            proc = self._probe = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                env=child_env(), **popen_flags())
        try:
            out, err = proc.communicate(timeout=120)
        except subprocess.TimeoutExpired:
            kill_tree(proc)
            raise LinkError("The site took too long to answer.", "network")
        finally:
            shutil.rmtree(scratch, ignore_errors=True)
        log = err.decode("utf-8", "replace")
        try:
            info = json.loads(out)
        except ValueError:
            info = None
        if not info:
            raise LinkError(*explain(log), log[-6000:])
        summary, picture = self._summary(url, info)
        token = uuid.uuid4().hex
        with self._lock:
            self._found[token] = {
                "picture": picture, "time": time.time(), "use_login": bool(use_login),
                # Playlists only list their items here, so those are looked up again.
                "info": out if info.get("_type", "video") == "video" and not summary["live"] else None}
            while len(self._found) > 5:
                self._found.pop(next(iter(self._found)))
        return {**summary, "token": token}

    def _summary(self, url, info) -> tuple[dict, bytes]:
        entries = info.get("entries")
        first = info
        if entries is not None:
            entries = [e for e in entries if e]
            if not entries:
                raise LinkError("No video was found at this link.", "unsupported")
            first = entries[0]
        formats = first.get("formats") or []
        # The short side is what people call "1080p", also for vertical video.
        sizes = {min(f["width"], f["height"]) if f.get("width") else f["height"]
                 for f in formats if f.get("height") and f.get("vcodec") != "none"}
        has_video = not formats or any(f.get("vcodec") != "none" for f in formats)
        top = max(sizes, default=0)
        heights = list(HEIGHTS[1:])
        if top:  # offer only steps this video really has
            heights = [h for h, below in zip(HEIGHTS, (*HEIGHTS[1:], 0))
                       if h < top * 1.05 and any(below * 1.05 < s <= h * 1.05 for s in sizes)]
        thumbs = first.get("thumbnails") or info.get("thumbnails") or []
        thumb = first.get("thumbnail") or (thumbs[-1].get("url") if thumbs else None)
        kind, picture = self._picture(thumb)
        return {
            "url": url, "site": site_name(url),
            "title": info.get("title") or first.get("title") or url,
            "by": info.get("channel") or info.get("uploader") or first.get("uploader") or "",
            "duration": None if entries else info.get("duration"),
            "count": len(entries) if entries else 1,
            "live": bool(first.get("is_live")),
            "has_video": has_video, "top": top, "heights": heights,
            "sizes": {} if entries else self._sizes(formats, info.get("duration"), heights),
            "thumbnail": f"data:{kind};base64,{base64.b64encode(picture).decode()}" if picture else "",
        }, picture

    @staticmethod
    def _sizes(formats, duration, heights) -> dict:
        """Estimated bytes for each choice, picking formats the way _command() asks yt-dlp to."""
        def size(f):
            return f.get("filesize") or f.get("filesize_approx") or (
                f["tbr"] * 125 * duration if f.get("tbr") and duration else None)

        def short(f):
            return min(f["width"], f["height"]) if f.get("width") else f["height"]

        videos = [f for f in formats if f.get("height") and f.get("vcodec") != "none"]
        sounds = [f for f in formats if f.get("vcodec") == "none" and f.get("acodec") not in (None, "none")]
        aac = [f for f in sounds if (f.get("acodec") or "").startswith(("mp4a", "aac"))]
        loudest = lambda fs: max(fs, key=lambda f: f.get("abr") or f.get("tbr") or 0, default=None)
        sound, best_sound = loudest(aac) or loudest(sounds), loudest(sounds)
        sizes = {}
        for choice in ["best", *heights]:
            fits = [f for f in videos if choice == "best" or short(f) <= choice * 1.05]
            if not fits:
                continue
            video = max(fits, key=lambda f: (short(f), f.get("fps") or 0,
                                             (f.get("vcodec") or "").startswith(("avc", "h264")), f.get("tbr") or 0))
            total = size(video)
            if total and video.get("acodec") == "none" and sound:
                total = total + size(sound) if size(sound) else None
            if total:
                sizes[str(choice)] = int(total)
        if best_sound and size(best_sound):
            sizes["original"] = int(size(best_sound))
        if aac and size(loudest(aac)):
            sizes["m4a"] = int(size(loudest(aac)))
        if duration:
            sizes["mp3"] = int(duration * 30000)  # best-quality variable MP3 is around 240 kbps
        return sizes

    @staticmethod
    def _picture(url) -> tuple[str, bytes]:
        """Fetch the preview picture here: several sites refuse to show it inside other pages."""
        if not url or not url.startswith(("http://", "https://")):
            return "", b""
        try:
            with open_url(url, 8) as r:
                kind = (r.headers.get_content_type() or "").lower()
                data = r.read(4_000_001)
            if kind in ("image/jpeg", "image/png", "image/webp", "image/gif") and len(data) <= 4_000_000:
                return kind, data
        except Exception:  # a missing picture must never stop a download
            pass
        return "", b""

    def _save_thumb(self, job_id, data: bytes) -> None:
        """Keep a small copy for the list; full-size previews would make it heavy."""
        if not data:
            return
        target = THUMBS_DIR / f"{job_id}.jpg"
        try:
            subprocess.run([self._tools.path("ffmpeg"), "-v", "error", "-y", "-i", "pipe:0", "-frames:v", "1",
                            "-vf", "scale=240:-2", "-q:v", "4", str(target)],
                           input=data, capture_output=True, timeout=20, env=child_env(), **popen_flags())
        except (OSError, subprocess.SubprocessError):
            return
        self._store.changed.set()

    def thumb(self, job_id: int) -> str:
        try:
            data = (THUMBS_DIR / f"{job_id}.jpg").read_bytes()
        except OSError:
            return ""
        return "data:image/jpeg;base64," + base64.b64encode(data).decode()

    # ---- queue -------------------------------------------------------------
    def add(self, url, title, mode, quality, use_login, count=1, token="") -> int:
        url = clean_url(url)
        if mode not in ("video", "audio"):
            raise LinkError("Unknown download type.")
        if mode == "audio" and quality not in AUDIO:
            raise LinkError("Unknown audio format.")
        if mode == "video" and quality != "best" and quality not in {str(h) for h in HEIGHTS}:
            raise LinkError("Unknown video quality.")
        with self._lock:
            found = self._found.pop(token, None)
        job_id = self._store.add_job(
            url=url, title=(title or url)[:500], site=site_name(url), mode=mode, quality=quality,
            count=int(count or 1), use_login=int(bool(use_login)), folder=self._store.settings()["folder"],
            status="paused")  # not picked up until its details are in place
        if found:
            if found["info"] and found["use_login"] == bool(use_login):
                scratch = TEMP_DIR / f"job-{job_id}"
                scratch.mkdir(parents=True, exist_ok=True)
                info = scratch / "info.json"
                info.write_bytes(found["info"])
                os.utime(info, (found["time"], found["time"]))
            threading.Thread(target=self._save_thumb, args=(job_id, found["picture"]), daemon=True).start()
        self._store.update_job(job_id, status="queued")
        self.pump()
        return job_id

    def pump(self) -> None:
        """Start queued jobs while there is room."""
        if not self._tools.ready():
            return
        with self._lock:
            while not self._closed and len(self._procs) < self._store.settings()["concurrent"]:
                job = self._store.next_queued()
                if not job:
                    return
                self._store.update_job(job["id"], status="running", error="", error_kind="", log="")
                self._progress[job["id"]] = {"stage": "Connecting"}
                self._procs[job["id"]] = None
                threading.Thread(target=self._run, args=(job,), daemon=True).start()

    def _run(self, job) -> None:
        job_id, scratch = job["id"], TEMP_DIR / f"job-{job['id']}"
        log, files, status = [], [], "failed"
        error = kind = ""
        try:
            Path(job["folder"]).mkdir(parents=True, exist_ok=True)
            # Start from the preview's details when they're fresh: it saves asking the site twice.
            info = scratch / "info.json"
            if info.is_file() and time.time() - info.stat().st_mtime < INFO_MAX_AGE:
                code = self._execute(job, self._command(job, scratch, info), log, files)
                info.unlink(missing_ok=True)
                if code and not files and job_id not in self._stopping and not self._closed:
                    log.append("The preview's details no longer work. Asking the site again.")
                    first = len(log)
                    code = self._execute(job, self._command(job, scratch), log, files)
                    if code:
                        log = log[min(first, len(log) - 1):]  # explain the second, real failure
            else:
                info.unlink(missing_ok=True)
                code = self._execute(job, self._command(job, scratch), log, files)
            text = "\n".join(log)
            if code == 0 and files:
                status = "done"
            elif code == 0:
                error, kind = "No video was found at this link.", "unsupported"
            else:
                error, kind = explain(text)
                if files:  # part of a playlist failed
                    status, error = "done", f"Some items were skipped. {error}"
        except InterruptedError:
            pass
        except LinkError as e:
            error, kind = str(e), e.kind
        except OSError as e:
            error, kind = explain("ERROR: " + str(e))
        with self._lock:
            self._procs.pop(job_id, None)
            self._progress.pop(job_id, None)
            stopped = self._stopping.pop(job_id, None)
            if stopped and status != "done":
                status, error, kind = stopped, "", ""
            if self._closed and status != "done":
                status, error, kind = "paused", "", ""
            values = {"status": status, "error": error, "error_kind": kind,
                      "log": "\n".join(log[-60:]) if error else ""}
            if files:
                values.update(path=files[0], files=len(files))
            self._store.update_job(job_id, **values)
        (scratch / "cookies.txt").unlink(missing_ok=True)
        if status in ("done", "cancelled"):
            shutil.rmtree(scratch, ignore_errors=True)  # failed and paused jobs keep parts to resume from
        self.pump()

    def _execute(self, job, cmd, log, files) -> int:
        with self._lock:
            if job["id"] in self._stopping or self._closed:
                raise InterruptedError
            proc = self._procs[job["id"]] = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                env=child_env(), **popen_flags())
        with proc.stdout:
            for raw in proc.stdout:
                self._line(job, raw.decode("utf-8", "replace").rstrip("\r\n"), log, files)
        return proc.wait()

    def _line(self, job, line, log, files) -> None:
        job_id = job["id"]
        if line.startswith("@DL|"):
            f = line.split("|")
            total = num(f[3]) or num(f[4])
            done = num(f[2])
            video, audio = f[7] not in ("none", "NA"), f[8] not in ("none", "NA")
            live = {"stage": "Downloading audio" if audio and not video else
                             "Downloading video" if video and not audio else "Downloading",
                    "percent": min(100, done * 100 / total) if total and done else None,
                    "done": done, "total": total, "speed": num(f[5]), "eta": num(f[6])}
            if num(f[10]) and num(f[10]) > 1:
                live["item"] = f"{f[9]} of {f[10]}"
            self._progress[job_id] = live
            self._store.changed.set()
        elif line.startswith("@PP|"):
            _, state, name = line.split("|", 2)
            if state == "started":
                stage = {"Merger": "Joining video and audio", "ExtractAudio": "Converting audio"}.get(name, "Finishing")
                self._progress[job_id] = {**self._progress.get(job_id, {}), "stage": stage, "percent": 100,
                                          "speed": None, "eta": None}
                self._store.changed.set()
        elif line.startswith("@OK|"):
            files.append(line[4:])
        elif line.startswith("@TI|"):
            if job["title"] == job["url"]:
                self._store.update_job(job_id, title=line[4:][:500])
        elif line.startswith("@TH|"):
            if not (THUMBS_DIR / f"{job_id}.jpg").exists() and job_id not in self._thumbed:
                self._thumbed.add(job_id)  # one try, with the first item of a playlist
                threading.Thread(target=lambda: self._save_thumb(job_id, self._picture(line[4:])[1]),
                                 daemon=True).start()
        elif line:
            log.append(line)
            del log[:-200]

    def _stop(self, job_id, status) -> bool:
        with self._lock:
            if job_id not in self._procs:
                return False
            self._stopping[job_id] = status
            proc = self._procs[job_id]
        if proc:
            kill_tree(proc)
        return True

    def cancel(self, job_id) -> None:
        with self._lock:
            if not self._stop(job_id, "cancelled"):
                job = self._store.job(job_id)
                if job and job["status"] in ("queued", "paused"):
                    self._store.update_job(job_id, status="cancelled")
                    shutil.rmtree(TEMP_DIR / f"job-{job_id}", ignore_errors=True)

    def retry(self, job_id, use_login=None) -> None:
        with self._lock:
            job = self._store.job(job_id)
            if not job or job_id in self._procs:
                return
            values = {"status": "queued", "error": "", "error_kind": ""}
            if use_login is not None:
                values["use_login"] = int(bool(use_login))
            self._store.update_job(job_id, **values)
        self.pump()

    def remove(self, ids: list[int]) -> list[int]:
        """Take jobs off the list; undo_remove() brings them back. Downloaded files stay."""
        with self._lock:
            ids = [i for i in ids if i not in self._procs]
            self._store.set_removed(ids, True)
        return ids

    def undo_remove(self, ids: list[int]) -> None:
        self._store.set_removed(ids, False)

    def forget(self, ids: list[int] | None = None) -> None:
        """Finish a removal: drop the entry, its picture and any partial download."""
        for job_id in self._store.delete_removed(ids):
            (THUMBS_DIR / f"{job_id}.jpg").unlink(missing_ok=True)
            shutil.rmtree(TEMP_DIR / f"job-{job_id}", ignore_errors=True)

    def progress(self) -> dict:
        with self._lock:
            return dict(self._progress)

    def active(self) -> int:
        return len(self._procs)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            procs = [p for p in self._procs.values() if p] + ([self._probe] if self._probe else [])
        for p in procs:
            kill_tree(p)

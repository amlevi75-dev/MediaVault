"""Downloads, verifies and updates yt-dlp, ffmpeg and Deno.

They live in the user's data folder, never inside the app, so yt-dlp can be
updated whenever a site changes without rebuilding anything.
"""
import gzip
import hashlib
import json
import os
import platform
import re
import shutil
import ssl
import stat
import subprocess
import tarfile
import threading
import time
import urllib.request
import zipfile
from pathlib import Path, PurePosixPath

import certifi

from .paths import LINUX, MACOS, TOOLS_DIR, WINDOWS, child_env, popen_flags

GITHUB = "https://github.com"
EXE = ".exe" if WINDOWS else ""
ARM = platform.machine().lower() in ("arm64", "aarch64")
STATE_FILE = TOOLS_DIR / "tools.json"


class ToolError(Exception):
    pass


def ssl_context():
    ctx = ssl.create_default_context()          # system certificates (company CAs included)
    ctx.load_verify_locations(certifi.where())  # plus the public set, for frozen macOS builds
    return ctx


def open_url(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": "MediaVault"})
    return urllib.request.urlopen(req, timeout=timeout, context=ssl_context())


def _safe_target(root: Path, name: str) -> Path:
    target = (root / name).resolve()
    if not target.is_relative_to(root.resolve()):
        raise ToolError(f"Unsafe path in archive: {name}")
    return target


def unzip(archive: Path, root: Path) -> None:
    """Unzip while keeping executable bits and symlinks, which zipfile drops."""
    with zipfile.ZipFile(archive) as z:
        links = []
        for info in z.infolist():
            target = _safe_target(root, info.filename)
            mode = info.external_attr >> 16
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            if stat.S_ISLNK(mode):
                links.append((root / info.filename, z.read(info).decode()))
                continue
            with z.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
            if mode and not WINDOWS:
                target.chmod((mode & 0o755) | 0o600)
        for link, dest in links:
            _safe_target(root, str(link.parent.relative_to(root) / dest))
            link.symlink_to(dest)


class Tools:
    def __init__(self, store):
        self._store = store
        self._lock = threading.Lock()
        self.busy = ""        # what is happening right now, for the UI
        self.percent = None
        self.error = ""
        try:
            self._state = json.loads(STATE_FILE.read_text("utf-8"))
        except (OSError, ValueError):
            self._state = {}
        self._prune()

    # ---- state -------------------------------------------------------------
    def _save(self):
        tmp = STATE_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self._state, indent=2), "utf-8")
        os.replace(tmp, STATE_FILE)

    def path(self, name):
        entry = self._state.get(name)
        if entry and Path(entry["path"]).is_file():
            return entry["path"]
        return None

    def ready(self) -> bool:
        return all(self.path(n) for n in ("yt-dlp", "ffmpeg", "deno"))

    def info(self) -> dict:
        return {
            "ready": self.ready(), "busy": self.busy, "percent": self.percent, "error": self.error,
            "versions": {n: self._state[n]["version"] for n in ("yt-dlp", "ffmpeg", "deno") if self.path(n)},
            "previous": (self._state.get("yt-dlp", {}).get("previous") or {}).get("version", ""),
        }

    def _prune(self):
        """Remove versions that are neither current nor the one kept for going back."""
        for name, entry in self._state.items():
            keep = {entry["dir"], (entry.get("previous") or {}).get("dir")}
            for d in (TOOLS_DIR / name).glob("*"):
                if d.is_dir() and d.name not in keep:
                    shutil.rmtree(d, ignore_errors=True)

    # ---- downloading -------------------------------------------------------
    def _fetch(self, url, dest: Path, sha256=None):
        digest = hashlib.sha256()
        with open_url(url, 60) as r, open(dest, "wb") as f:
            total = int(r.headers.get("Content-Length") or 0)
            done = 0
            while chunk := r.read(1 << 18):
                f.write(chunk)
                digest.update(chunk)
                done += len(chunk)
                self.percent = round(done * 100 / total) if total else None
        self.percent = None
        if total and done != total:
            raise ToolError("The download was cut off. Try again.")
        if sha256 and digest.hexdigest() != sha256.lower():
            raise ToolError(f"{dest.name} did not match its published checksum, so it was discarded.")

    @staticmethod
    def _text(url) -> str:
        with open_url(url) as r:
            return r.read(1 << 20).decode("utf-8", "replace")

    @staticmethod
    def _latest_tag(repo, asset) -> str:
        """Read the version from GitHub's redirect; this avoids its API rate limits."""
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a):
                return None
        opener = urllib.request.build_opener(NoRedirect, urllib.request.HTTPSHandler(context=ssl_context()))
        try:
            opener.open(f"{GITHUB}/{repo}/releases/latest/download/{asset}", timeout=30).close()
        except urllib.error.HTTPError as e:
            m = re.search(r"/releases/download/([^/]+)/", e.headers.get("Location") or "")
            if m:
                return m.group(1)
            raise
        raise ToolError(f"Could not find the latest version of {repo}.")

    def _activate(self, name, version, folder: Path, exe: Path, test_args):
        if not WINDOWS:
            exe.chmod(0o755)
        try:
            r = subprocess.run([str(exe), *test_args], capture_output=True, timeout=120,
                               env=child_env(), stdin=subprocess.DEVNULL, **popen_flags())
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ToolError(f"{name} {version} does not start on this computer: {e}")
        if r.returncode:
            raise ToolError(f"{name} {version} does not start on this computer: "
                            + r.stderr.decode("utf-8", "replace")[-300:])
        old = self._state.get(name)
        entry = {"version": version, "path": str(exe), "dir": folder.name}
        if old and old["dir"] != folder.name:
            entry["previous"] = {k: old[k] for k in ("version", "path", "dir")}
        self._state[name] = entry
        self._save()

    def _folder(self, name, version) -> Path:
        base = TOOLS_DIR / name
        folder = base / re.sub(r"[^\w.-]", "_", version)
        if folder.exists():  # leftover of a failed attempt, or a reinstall
            folder = base / f"{folder.name}-{int(time.time())}"
        folder.mkdir(parents=True)
        return folder

    def _install(self, name, version, fill, exe_name, test_args):
        folder = self._folder(name, version)
        try:
            fill(folder)
            self._activate(name, version, folder, folder / exe_name, test_args)
        except BaseException:
            shutil.rmtree(folder, ignore_errors=True)
            raise

    def _install_ytdlp(self, tag):
        if WINDOWS:
            asset, exe = ("yt-dlp_win_arm64.zip", "yt-dlp_arm64.exe") if ARM else ("yt-dlp_win.zip", "yt-dlp.exe")
        elif MACOS:
            asset, exe = "yt-dlp_macos.zip", "yt-dlp_macos"
        else:
            exe = "yt-dlp_linux_aarch64" if ARM else "yt-dlp_linux"
            asset = exe + ".zip"
        base = f"{GITHUB}/yt-dlp/yt-dlp/releases/download/{tag}"
        sums = dict(reversed(line.split()) for line in self._text(f"{base}/SHA2-256SUMS").splitlines() if line.strip())

        def fill(folder):
            archive = folder / asset
            self._fetch(f"{base}/{asset}", archive, sums[asset])
            unzip(archive, folder)
            archive.unlink()
        self._install("yt-dlp", tag, fill, exe, ["--ignore-config", "--version"])

    def _install_deno(self, tag):
        target = ("aarch64" if ARM else "x86_64") + "-" + (
            "pc-windows-msvc" if WINDOWS else "apple-darwin" if MACOS else "unknown-linux-gnu")
        asset = f"deno-{target}.zip"
        url = f"{GITHUB}/denoland/deno/releases/download/{tag}/{asset}"
        m = re.search(r"\b[0-9a-fA-F]{64}\b", self._text(url + ".sha256sum"))
        if not m:
            raise ToolError("Deno's checksum is missing.")

        def fill(folder):
            archive = folder / asset
            self._fetch(url, archive, m.group(0))
            unzip(archive, folder)
            archive.unlink()
        self._install("deno", tag, fill, "deno" + EXE, ["--version"])

    def _install_ffmpeg(self):
        if MACOS:
            # A Homebrew copy is preferred; otherwise fetch static builds.
            for d in ("/opt/homebrew/bin", "/usr/local/bin"):
                if all(os.access(f"{d}/{x}", os.X_OK) for x in ("ffmpeg", "ffprobe")):
                    self._state["ffmpeg"] = {"version": "Homebrew", "path": f"{d}/ffmpeg", "dir": "-"}
                    return self._save()
            repo = f"{GITHUB}/eugeneware/ffmpeg-static/releases"
            tag = self._latest_tag("eugeneware/ffmpeg-static", "ffmpeg-darwin-arm64.gz")

            def fill(folder):
                for x in ("ffmpeg", "ffprobe"):
                    gz = folder / f"{x}.gz"
                    # This project publishes no checksum file; HTTPS is the only protection here.
                    self._fetch(f"{repo}/download/{tag}/{x}-darwin-{'arm64' if ARM else 'x64'}.gz", gz)
                    with gzip.open(gz) as src, open(folder / x, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    (folder / x).chmod(0o755)
                    gz.unlink()
            return self._install("ffmpeg", tag, fill, "ffmpeg", ["-version"])

        asset = "ffmpeg-master-latest-" + (
            ("winarm64" if ARM else "win64") if WINDOWS else ("linuxarm64" if ARM else "linux64")
        ) + "-gpl" + (".zip" if WINDOWS else ".tar.xz")
        base = f"{GITHUB}/yt-dlp/FFmpeg-Builds/releases/download/latest"
        m = re.search(rf"^([0-9a-f]{{64}})\s+\*?{re.escape(asset)}$", self._text(f"{base}/checksums.sha256"), re.M)
        if not m:
            raise ToolError("ffmpeg's checksum is missing.")

        def fill(folder):
            archive = folder / asset
            self._fetch(f"{base}/{asset}", archive, m.group(1))
            wanted = {"ffmpeg" + EXE, "ffprobe" + EXE}
            if WINDOWS:
                with zipfile.ZipFile(archive) as z:
                    for n in z.namelist():
                        if PurePosixPath(n).name in wanted:
                            with z.open(n) as src, open(folder / PurePosixPath(n).name, "wb") as dst:
                                shutil.copyfileobj(src, dst)
            else:
                with tarfile.open(archive) as t:
                    for member in t:
                        if member.isfile() and PurePosixPath(member.name).name in wanted:
                            out = folder / PurePosixPath(member.name).name
                            with t.extractfile(member) as src, open(out, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                            out.chmod(0o755)
            archive.unlink()
        self._install("ffmpeg", time.strftime("%Y.%m.%d"), fill, "ffmpeg" + EXE, ["-version"])

    # ---- public actions ----------------------------------------------------
    def ensure(self, check_updates=False) -> None:
        """Install whatever is missing; optionally update yt-dlp and Deno."""
        if not self._lock.acquire(blocking=False):
            return
        self.error = ""
        try:
            for name, repo, asset, install in (
                ("yt-dlp", "yt-dlp/yt-dlp", "SHA2-256SUMS", self._install_ytdlp),
                ("deno", "denoland/deno", "deno-x86_64-unknown-linux-gnu.zip", self._install_deno),
            ):
                have = self.path(name)
                if have and not check_updates:
                    continue
                self.busy = f"Checking {name}" if have else f"Getting {name}"
                tag = self._latest_tag(repo, asset)
                if not have or self._state[name]["version"] != tag:
                    self.busy = f"Updating {name}" if have else f"Getting {name}"
                    install(tag)
            if not self.path("ffmpeg"):
                self.busy = "Getting ffmpeg"
                self._install_ffmpeg()
            if check_updates:
                self._store.set_settings(last_update_check=time.time())
        except ToolError as e:
            self.error = str(e)
        except Exception as e:  # network, disk, proxy...
            self.error = f"{self.busy} failed: {e}"
        finally:
            self.busy, self.percent = "", None
            self._lock.release()

    def startup(self) -> None:
        s = self._store.settings()
        self.ensure(check_updates=s["auto_update"] and time.time() - s["last_update_check"] > 86400)

    def go_back(self) -> None:
        """Return to the previous yt-dlp and stop automatic updates from undoing it."""
        with self._lock:
            entry = self._state.get("yt-dlp", {})
            prev = entry.get("previous")
            if not prev or not Path(prev["path"]).is_file():
                raise ToolError("There is no earlier yt-dlp to go back to.")
            self._state["yt-dlp"] = {**prev, "previous": {k: entry[k] for k in ("version", "path", "dir")}}
            self._save()
        self._store.set_settings(auto_update=False)

"""What the window's page can call. Every method returns plain data."""
import functools
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import webview

from . import __version__
from .engine import BROWSERS, LinkError
from .paths import MACOS, THUMBS_DIR, WINDOWS, child_env
from .tools import ToolError


def safe(fn):
    """Send problems to the page as {error: ...} instead of a Python traceback."""
    @functools.wraps(fn)
    def wrapper(*args):
        try:
            return fn(*args) or {}
        except LinkError as e:
            return {"error": str(e), "kind": e.kind, "log": e.log}
        except ToolError as e:
            return {"error": str(e)}
        except Exception as e:
            return {"error": f"Unexpected problem: {e}"}
    return wrapper


class Api:
    # Names starting with "_" are not exposed to the page.
    def __init__(self, store, tools, engine):
        self._store, self._tools, self._engine = store, tools, engine
        self._window = None
        self._fresh = threading.Event()   # the page (re)loaded and needs everything
        self._pusher = None

    # ---- keeping the page up to date ---------------------------------------
    def _snapshot(self) -> tuple[dict, dict]:
        live = self._engine.progress()
        pictures = {int(p.stem) for p in THUMBS_DIR.glob("*.jpg") if p.stem.isdigit()}
        jobs = {}
        for j in self._store.jobs():
            j["live"] = live.get(j["id"])
            j["missing"] = j["status"] == "done" and not os.path.exists(j["path"])
            j["thumb"] = j["id"] in pictures
            jobs[j["id"]] = j
        return jobs, {"tools": self._tools.info(), "settings": self._store.settings(), "version": __version__}

    def _push(self) -> None:
        """Send the page only what changed. One thread does this, so updates stay in order."""
        sent_jobs, sent_rest, number = {}, {}, 0
        while not self._window.events.closed.is_set():
            # Wake on changes. Otherwise look now and then for files that were moved or deleted.
            self._store.changed.wait(0.3 if self._tools.busy else 5)
            self._store.changed.clear()
            if self._fresh.is_set():
                self._fresh.clear()
                sent_jobs, sent_rest = {}, {}
            try:
                jobs, rest = self._snapshot()
            except Exception as e:
                print(f"MediaVault: could not read the list: {e}")
                continue
            patch = {k: v for k, v in rest.items() if sent_rest.get(k) != v}
            changed = [j for i, j in jobs.items() if sent_jobs.get(i) != j]
            gone = [i for i in sent_jobs if i not in jobs]
            if changed:
                patch["jobs"] = changed
            if gone:
                patch["gone"] = gone
            if patch:
                number += 1
                first = not sent_rest
                sent_jobs, sent_rest = jobs, rest
                self._window.state["patch"] = {"number": number, "first": first, **patch}
            time.sleep(0.2)  # at most five updates a second

    @safe
    def ready(self):
        self._fresh.set()
        self._store.changed.set()
        if not self._pusher:
            self._pusher = threading.Thread(target=self._push, daemon=True)
            self._pusher.start()

    @safe
    def thumb(self, job_id):
        return {"image": self._engine.thumb(int(job_id))}

    @safe
    def log(self, job_id):
        return {"log": (self._store.job(int(job_id)) or {}).get("log", "")}

    @safe
    def look(self, text, use_login):
        links = re.findall(r"https?://\S+", text)
        if len(links) > 1:
            return {"links": list(dict.fromkeys(links))}
        return self._engine.probe(links[0] if links else text, use_login)

    @safe
    def download(self, items, mode, quality, use_login):
        for item in items:
            self._engine.add(item["url"], item.get("title"), mode, quality, use_login,
                             item.get("count", 1), item.get("token", ""))
        self._store.set_settings(last_mode=mode, **{f"last_{mode}": quality})

    @safe
    def cancel(self, job_id):
        self._engine.cancel(int(job_id))

    @safe
    def retry(self, job_id, use_login=None):
        self._engine.retry(int(job_id), use_login)

    @safe
    def remove(self, job_id):
        return {"removed": self._engine.remove([int(job_id)])}

    @safe
    def clear_finished(self):
        return {"removed": self._engine.remove(self._store.finished_ids())}

    @safe
    def undo_remove(self, ids):
        self._engine.undo_remove([int(i) for i in ids])

    @safe
    def forget(self, ids):
        self._engine.forget([int(i) for i in ids])

    @safe
    def show(self, job_id):
        path = self._store.job(int(job_id))["path"]
        if not os.path.exists(path):
            return {"error": "The file was moved or deleted."}
        if WINDOWS:
            subprocess.Popen(f'explorer /select,"{path}"')
        elif MACOS:
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", os.path.dirname(path)], env=child_env())

    @safe
    def play(self, job_id):
        path = self._store.job(int(job_id))["path"]
        if not os.path.exists(path):
            return {"error": "The file was moved or deleted."}
        if WINDOWS:
            os.startfile(path)
        else:
            subprocess.Popen(["open" if MACOS else "xdg-open", path], env=child_env())

    @safe
    def choose_folder(self):
        picked = self._window.create_file_dialog(webview.FileDialog.FOLDER)
        if picked:
            self._store.set_settings(folder=str(picked[0]))

    @safe
    def choose_login_file(self):
        picked = self._window.create_file_dialog(webview.FileDialog.OPEN, file_types=("Cookies file (*.txt)",))
        if picked:
            head = Path(picked[0]).read_text("utf-8", "replace")[:200]
            if "HTTP Cookie File" not in head:
                return {"error": "That isn't a cookies.txt file. Export it in Netscape format."}
            self._store.set_settings(login_source="file", login_file=str(picked[0]))

    @safe
    def set_login(self, source):
        if source not in ("", *BROWSERS):
            raise ValueError("Unknown browser")
        self._store.set_settings(login_source=source)

    @safe
    def set_concurrent(self, n):
        self._store.set_settings(concurrent=max(1, min(5, int(n))))
        self._engine.pump()

    @safe
    def set_auto_update(self, on):
        self._store.set_settings(auto_update=bool(on))

    @safe
    def update_tools(self):
        def work():
            self._tools.ensure(check_updates=True)
            self._engine.pump()
        threading.Thread(target=work, daemon=True).start()

    @safe
    def go_back(self):
        self._tools.go_back()

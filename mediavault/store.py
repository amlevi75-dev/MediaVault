"""SQLite storage for settings and the download list."""
import json
import sqlite3
import threading
import time

from .paths import DEFAULT_FOLDER

DEFAULTS = {
    "folder": str(DEFAULT_FOLDER),
    "concurrent": 2,
    "login_source": "",      # "", a browser name, or "file"
    "login_file": "",
    "auto_update": True,
    "last_update_check": 0,
    # What was chosen for the previous download, offered again next time.
    "last_mode": "video",
    "last_video": "best",
    "last_audio": "mp3",
}
JOB_FIELDS = ("url", "title", "site", "mode", "quality", "count", "use_login", "folder",
              "status", "path", "files", "error", "error_kind", "log")


class Store:
    def __init__(self, path):
        self.changed = threading.Event()  # tells the window there is something new to show
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, value TEXT)")
            self._db.execute("""CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY AUTOINCREMENT, created REAL, url TEXT, title TEXT,
                site TEXT, mode TEXT, quality TEXT, count INTEGER DEFAULT 1, use_login INTEGER, folder TEXT, status TEXT,
                path TEXT DEFAULT '', files INTEGER DEFAULT 0, error TEXT DEFAULT '',
                error_kind TEXT DEFAULT '', log TEXT DEFAULT '')""")
            columns = {r["name"] for r in self._db.execute("PRAGMA table_info(jobs)")}
            if "removed" not in columns:  # list saved by version 2.0
                self._db.execute("ALTER TABLE jobs ADD COLUMN removed INTEGER DEFAULT 0")
            # Anything left active belongs to a session that was closed.
            self._db.execute("UPDATE jobs SET status='paused' WHERE status IN ('queued','running')")

    def settings(self) -> dict:
        with self._lock:
            rows = self._db.execute("SELECT key, value FROM settings").fetchall()
        return {**DEFAULTS, **{r["key"]: json.loads(r["value"]) for r in rows}}

    def set_settings(self, **values) -> None:
        with self._lock, self._db:
            for key, value in values.items():
                if key not in DEFAULTS:
                    raise KeyError(key)
                self._db.execute("INSERT OR REPLACE INTO settings VALUES(?,?)", (key, json.dumps(value)))
        self.changed.set()

    def add_job(self, **job) -> int:
        job.setdefault("status", "queued")
        cols = [c for c in JOB_FIELDS if c in job]
        with self._lock, self._db:
            cur = self._db.execute(
                f"INSERT INTO jobs(created,{','.join(cols)}) VALUES(?{',?' * len(cols)})",
                [time.time()] + [job[c] for c in cols])
        self.changed.set()
        return cur.lastrowid

    def update_job(self, job_id: int, **values) -> None:
        cols = [c for c in values if c in JOB_FIELDS]
        with self._lock, self._db:
            self._db.execute(f"UPDATE jobs SET {','.join(c + '=?' for c in cols)} WHERE id=?",
                             [values[c] for c in cols] + [job_id])
        self.changed.set()

    def job(self, job_id: int):
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        return dict(row) if row else None

    def jobs(self, limit=300) -> list[dict]:
        """The visible list, newest first. Logs stay behind: they are large and rarely read."""
        with self._lock:
            rows = self._db.execute(
                """SELECT id, url, title, site, mode, quality, count, use_login, status, path, files,
                   error, error_kind, log != '' AS has_log
                   FROM jobs WHERE removed=0 ORDER BY id DESC LIMIT ?""", (limit,)).fetchall()
        return [dict(r) for r in rows]

    def next_queued(self):
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE status='queued' AND removed=0 ORDER BY id LIMIT 1").fetchone()
        return dict(row) if row else None

    def set_removed(self, ids: list[int], removed: bool) -> None:
        """Hide from the list, or bring back. Nothing is deleted until delete_removed()."""
        with self._lock, self._db:
            self._db.executemany("UPDATE jobs SET removed=? WHERE id=?", [(int(removed), i) for i in ids])
        self.changed.set()

    def finished_ids(self) -> list[int]:
        with self._lock:
            return [r["id"] for r in self._db.execute(
                "SELECT id FROM jobs WHERE removed=0 AND status IN ('done','cancelled')")]

    def delete_removed(self, ids: list[int] | None = None) -> list[int]:
        """Delete hidden jobs for good: all of them, or only the given ones. Returns what went."""
        with self._lock, self._db:
            gone = [r["id"] for r in self._db.execute("SELECT id FROM jobs WHERE removed=1")
                    if ids is None or r["id"] in ids]
            self._db.executemany("DELETE FROM jobs WHERE id=?", [(i,) for i in gone])
        return gone

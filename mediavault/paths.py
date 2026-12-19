"""Where things live on each OS, and helpers for starting other programs."""
import os
import subprocess
import sys
from pathlib import Path

from platformdirs import user_data_dir, user_downloads_dir

WINDOWS = sys.platform == "win32"
MACOS = sys.platform == "darwin"
LINUX = sys.platform.startswith("linux")

DATA_DIR = Path(os.environ.get("MEDIAVAULT_DATA") or user_data_dir("MediaVault", False))
TOOLS_DIR = DATA_DIR / "tools"
TEMP_DIR = DATA_DIR / "temp"
THUMBS_DIR = DATA_DIR / "thumbs"
DB_FILE = DATA_DIR / "mediavault.db"
DEFAULT_FOLDER = Path(user_downloads_dir()) / "MediaVault"
WEB_DIR = Path(__file__).parent / "web"


def ensure_dirs() -> None:
    for d in (DATA_DIR, TOOLS_DIR, TEMP_DIR, THUMBS_DIR):
        d.mkdir(parents=True, exist_ok=True)
    if not WINDOWS:
        DATA_DIR.chmod(0o700)


def child_env() -> dict:
    """Environment for child programs, undoing what PyInstaller changes."""
    env = dict(os.environ, PYTHONUTF8="1", PYTHONIOENCODING="utf-8")
    if getattr(sys, "frozen", False):
        env["PYINSTALLER_RESET_ENVIRONMENT"] = "1"
        for var in ("LD_LIBRARY_PATH", "DYLD_LIBRARY_PATH"):
            original = env.pop(var + "_ORIG", None)
            env.pop(var, None)
            if original:
                env[var] = original
    return env


def popen_flags() -> dict:
    """Hide console windows on Windows; give each child its own group elsewhere."""
    if WINDOWS:
        return {"creationflags": subprocess.CREATE_NO_WINDOW}
    return {"start_new_session": True}

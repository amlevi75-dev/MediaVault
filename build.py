"""Build a standalone app for the OS this runs on. Result: dist/MediaVault

Run it with the project's own Python, after the app has been started once:
  Linux/macOS:  .venv/bin/python build.py
  Windows:      .venv\\Scripts\\python build.py
"""
import os
import subprocess
import sys

subprocess.check_call([sys.executable, "-m", "pip", "install", "-q", "pyinstaller>=6.10"])
cmd = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--windowed", "--name", "MediaVault",
       "--add-data", f"mediavault/web{os.pathsep}mediavault/web"]
if sys.platform.startswith("linux"):
    cmd += ["--hidden-import", "PyQt6.QtWebEngineWidgets", "--hidden-import", "PyQt6.QtWebChannel"]
subprocess.check_call(cmd + ["launcher.py"])
print("\nDone. The app is in the dist folder.")

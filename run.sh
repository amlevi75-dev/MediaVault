#!/usr/bin/env bash
# Starts MediaVault on Linux and macOS. The first run sets everything up.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"
PY="${PYTHON:-python3}"
command -v "$PY" >/dev/null || { echo "Python 3.10 or newer is needed: https://www.python.org/downloads/"; exit 1; }
"$PY" -c 'import sys; sys.exit(sys.version_info < (3, 10))' || { echo "Python 3.10 or newer is needed. You have $("$PY" --version)."; exit 1; }
if [ "$(uname)" = Linux ]; then
  need=()
  "$PY" -c 'import ensurepip, venv' 2>/dev/null || need+=(python3-venv)
  [[ "$(/sbin/ldconfig -p)" == *libxcb-cursor.so.0* ]] || need+=(libxcb-cursor0)
  if [ ${#need[@]} -gt 0 ]; then echo "Install these first, then run this again:"; echo "  sudo apt install ${need[*]}"; exit 1; fi
fi
if ! cmp -s requirements.txt .venv/installed.txt; then
  echo "Setting up MediaVault (first run only)..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install -q --disable-pip-version-check -r requirements.txt
  cp requirements.txt .venv/installed.txt
fi
exec .venv/bin/python -m mediavault "$@"

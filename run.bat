@echo off
rem Starts MediaVault on Windows. The first run sets everything up.
setlocal
cd /d "%~dp0"
fc /b requirements.txt .venv\installed.txt >nul 2>&1
if not errorlevel 1 goto start
set "PY="
for %%v in (3.13 3.12 3.11 3.10) do if not defined PY (
  py -%%v -c "" >nul 2>&1 && set "PY=py -%%v"
)
if not defined PY (
  python -c "import sys; sys.exit(not (3,10) <= sys.version_info[:2] <= (3,13))" >nul 2>&1 && set "PY=python"
)
if not defined PY (
  echo Python 3.10 to 3.13 is needed. Install it from https://www.python.org/downloads/ and run this again.
  pause
  exit /b 1
)
echo Setting up MediaVault ^(first run only^)...
%PY% -m venv .venv || goto failed
.venv\Scripts\python -m pip install -q --disable-pip-version-check -r requirements.txt || goto failed
copy /y requirements.txt .venv\installed.txt >nul
:start
start "" .venv\Scripts\pythonw.exe -m mediavault %*
exit /b 0
:failed
echo Setup failed. The message above says why.
pause
exit /b 1

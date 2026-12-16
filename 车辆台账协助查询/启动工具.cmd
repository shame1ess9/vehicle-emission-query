@echo off
setlocal
cd /d "%~dp0"
set "PYTHONDONTWRITEBYTECODE=1"
set "PYTHONUTF8=1"
set "PY="
if exist ".venv\Scripts\python.exe" set "PY=%~dp0.venv\Scripts\python.exe"
if not defined PY if exist "%LOCALAPPDATA%\Programs\Python\Python314\python.exe" set "PY=%LOCALAPPDATA%\Programs\Python\Python314\python.exe"
if not defined PY set "PY=python"
"%PY%" -B -c "import sys,tkinter,sqlite3;assert sys.maxsize>2**32 and sys.version_info[:2]==(3,14)"
if errorlevel 1 goto :bad
if /i "%~1"=="--self-test" goto :test
"%PY%" -B -X utf8 app.py
if errorlevel 1 goto :bad
exit /b 0
:test
"%PY%" -B -X utf8 -m unittest discover -v
exit /b %errorlevel%
:bad
echo Launch failed. See README.md: Windows x64, Python 3.14 x64 with Tcl/Tk and Microsoft Edge.
pause
exit /b 1
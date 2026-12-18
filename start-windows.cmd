@echo off
setlocal
cd /d "%~dp0"
set PYTHONUTF8=1
if not exist "runtime\python.exe" goto setup
"runtime\python.exe" -E -s -X utf8 bootstrap.py || goto fail
exit /b 0
:setup
if exist ".venv\Scripts\uvicorn.exe" goto run
where uv >nul 2>&1
if errorlevel 1 goto python
uv venv --python 3.12 || goto fail
uv pip install -r requirements.txt || goto fail
goto run
:python
py -3.12 -m venv .venv || goto fail
".venv\Scripts\python.exe" -m pip install -r requirements.txt || goto fail
:run
".venv\Scripts\python.exe" bootstrap.py || goto fail
exit /b 0
:fail
echo Check your network and install uv or Python 3.12 x64. See README.md
pause
exit /b 1

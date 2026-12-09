@echo off
cd /d "%~dp0"
set "PY=%USERPROFILE%\miniconda3\python.exe"
if not exist "%PY%" set "PY=python"
echo Using Python: %PY%
"%PY%" gui_server.py
pause

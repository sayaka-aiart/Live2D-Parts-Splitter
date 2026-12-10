@echo off
set "PY=%USERPROFILE%\miniconda3\python.exe"
if not exist "%PY%" set "PY=python"
echo Using Python: %PY%
"%PY%" -m pip install --isolated -U google-genai pillow numpy opencv-python requests
echo.
echo Done! Close this window and run start_gui.bat
pause

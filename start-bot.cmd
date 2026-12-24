@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -X utf8 -u "%~dp0bot.py" run
pause

@echo off
cd /d "%~dp0"
".venv\Scripts\python.exe" -m agent.main --test %*
pause

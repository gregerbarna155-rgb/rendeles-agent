@echo off
REM Az agent indítása (ezt hívja a Feladatütemező is).
cd /d "%~dp0"
".venv\Scripts\python.exe" -m agent.main >> logs\konzol.log 2>&1

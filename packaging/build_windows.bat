@echo off
REM ===== Exe + telepítő készítése Windowson (csak a FEJLESZTŐ gépén kell, az ügyfélnél nem) =====
REM Előfeltétel: Python 3.12 és Inno Setup 6 (https://jrsoftware.org/isinfo.php) telepítve.
cd /d "%~dp0\.."
if not exist .venv-build python -m venv .venv-build
call .venv-build\Scripts\activate
pip install -r requirements.txt pyinstaller || goto :err
pyinstaller --noconfirm --clean packaging\RendelesAgent.spec || goto :err
"%ProgramFiles(x86)%\Inno Setup 6\ISCC.exe" packaging\installer.iss || goto :err
echo.
echo KESZ: a telepito itt van: dist\installer\
pause
exit /b 0
:err
echo HIBA tortent a build kozben.
pause
exit /b 1

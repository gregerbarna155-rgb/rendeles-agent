"""A gépen lévő Claude Code állapota (telepítve? bejelentkezve?) és a bejelentkezés elindítása.

A felület piros sávja a status()-t mutatja; a 'Bejelentkezés' gomb és a telepítő vége az open_login()-t
(vagy a 'RendelesAgent.exe --claude-belepes' parancsot) hívja.
"""
import json
import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

log = logging.getLogger(__name__)
INSTALL_PS = "irm https://claude.ai/install.ps1 | iex"  # a Claude Code hivatalos Windows-telepítője


def find_claude(cmd: str = "claude") -> str:
    exe = shutil.which(cmd)
    if exe:
        return exe
    home = Path(os.environ.get("USERPROFILE") or Path.home())
    for p in (home / ".local" / "bin" / "claude.exe", Path(os.environ.get("APPDATA", "")) / "npm" / "claude.cmd"):
        if p.is_file():
            return str(p)
    return ""


def status(cmd: str = "claude") -> dict:
    exe = find_claude(cmd)
    if not exe:
        return {"telepitve": False, "belepve": False,
                "uzenet": "A Claude Code nincs telepítve ezen a gépen, ezért a hívásokat nem tudja elemezni."}
    try:
        p = subprocess.run([exe, "auth", "status", "--json"], capture_output=True, text=True, encoding="utf-8",
                           timeout=30, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        st = json.loads(p.stdout or "{}")
    except Exception as e:  # noqa: BLE001
        return {"telepitve": True, "belepve": False, "uzenet": f"A Claude Code állapota nem kérdezhető le: {e}"}
    if st.get("loggedIn"):
        return {"telepitve": True, "belepve": True, "uzenet": "A Claude be van jelentkezve.",
                "mod": st.get("authMethod", "")}
    return {"telepitve": True, "belepve": False,
            "uzenet": "A Claude nincs bejelentkezve: a hívásokat most nem tudja elemezni. Jelentkezz be!"}


def open_login(cmd: str = "claude") -> str:
    """Új ablakban elindítja a bejelentkezést (ha kell, előbb a Claude Code telepítését). Azonnal visszatér."""
    exe = find_claude(cmd)
    if sys.platform != "win32":
        raise RuntimeError("A bejelentkezés indítása csak Windowson támogatott")
    flags = getattr(subprocess, "CREATE_NEW_CONSOLE", 0)
    if exe:
        script = (f'Write-Host "Claude bejelentkezes - a bongeszoben jelentkezz be a Claude fiokoddal." ; '
                  f'& "{exe}" auth login --claudeai ; Write-Host "" ; Read-Host "Kesz. Enter a bezarashoz"')
    else:
        script = (f'Write-Host "A Claude Code telepitese..." ; {INSTALL_PS} ; '
                  f'$env:Path += ";$env:USERPROFILE\\.local\\bin" ; '
                  f'Write-Host "Claude bejelentkezes - a bongeszoben jelentkezz be a Claude fiokoddal." ; '
                  f'claude auth login --claudeai ; Write-Host "" ; Read-Host "Kesz. Enter a bezarashoz"')
    subprocess.Popen(["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                     creationflags=flags)
    return "telepites+belepes" if not exe else "belepes"


def cli_login_check() -> int:
    """'RendelesAgent.exe --claude-belepes': ellenőriz, és ha kell, elindítja a bejelentkezést."""
    st = status()
    print(st["uzenet"])
    if st["belepve"]:
        return 0
    try:
        open_login()
        print("Megnyílt a bejelentkezési ablak. A böngészőben jelentkezz be a Claude fiókoddal.")
    except Exception as e:  # noqa: BLE001
        print(f"A bejelentkezés nem indítható: {e}. Futtasd kézzel: claude auth login")
        return 1
    return 0

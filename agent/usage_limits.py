"""A Claude előfizetés felhasználási korlátai (5 órás munkamenet és heti limit).

Ugyanazt az adatot kérdezi le, amit a Claude Code '/usage' parancsa mutat
(GET https://api.anthropic.com/api/oauth/usage), a gépen bejelentkezett Claude Code
belépési adataival (%USERPROFILE%\\.claude\\.credentials.json). Ez nem hivatalosan
dokumentált végpont: ha megváltozik vagy nem elérhető, a felület ezt jelzi, a program
többi része ettől függetlenül működik. A tokent nem frissíti és nem módosítja.
"""
import json
import logging
import os
import threading
import time
from pathlib import Path

import requests

log = logging.getLogger(__name__)
URL = "https://api.anthropic.com/api/oauth/usage"
CACHE_SECONDS = 180
_cache = {"t": 0, "data": None}
_lock = threading.Lock()

LABELS = {
    "five_hour": "Munkamenet (5 órás ablak)",
    "seven_day": "Heti limit (összes modell)",
    "seven_day_opus": "Heti limit – Opus",
    "seven_day_sonnet": "Heti limit – Sonnet",
}


def _cred_paths():
    paths = []
    if os.environ.get("CLAUDE_CONFIG_DIR"):
        paths.append(Path(os.environ["CLAUDE_CONFIG_DIR"]) / ".credentials.json")
    paths.append(Path.home() / ".claude" / ".credentials.json")
    return paths


def _read_creds():
    for p in _cred_paths():
        try:
            if p.exists():
                d = json.loads(p.read_text(encoding="utf-8"))
                return d.get("claudeAiOauth") or {}
        except Exception as e:  # noqa: BLE001
            log.debug("Claude belépési adat olvasási hiba: %s", e)
    return None


def fetch(force=False) -> dict:
    with _lock:
        if not force and _cache["data"] and time.time() - _cache["t"] < CACHE_SECONDS:
            return _cache["data"]
        res = _fetch()
        # hibánál is gyorsítótárazunk, hogy ne terheljük a szolgáltatást
        _cache.update(t=time.time(), data=res)
        return res


_bg = {"running": False}


def get_cached() -> dict:
    """Azonnal visszaadja a legutóbbi eredményt; ha régi, a háttérben frissíti (nem blokkol)."""
    stale = not _cache["data"] or time.time() - _cache["t"] >= CACHE_SECONDS
    if stale and not _bg["running"]:
        _bg["running"] = True

        def run():
            try:
                fetch()
            finally:
                _bg["running"] = False
        threading.Thread(target=run, daemon=True).start()
    return _cache["data"] or {"ok": False, "windows": [], "error": None, "loading": True}


def _fetch() -> dict:
    out = {"ok": False, "windows": [], "plan": None, "error": None, "fetched_at": time.time()}
    cred = _read_creds()
    if cred is None:
        out["error"] = "Nem találom a Claude Code bejelentkezést ezen a gépen."
        return out
    out["plan"] = cred.get("subscriptionType") or cred.get("rateLimitTier")
    tok = cred.get("accessToken")
    if not tok:
        out["error"] = "A Claude Code nincs bejelentkezve."
        return out
    exp = cred.get("expiresAt")
    if exp and float(exp) / 1000 < time.time():
        out["error"] = "A Claude belépés lejárt; a következő hívás feldolgozásakor a Claude Code frissíti."
        return out
    try:
        r = requests.get(URL, timeout=15, headers={
            "Authorization": f"Bearer {tok}", "anthropic-beta": "oauth-2025-04-20",
            "Content-Type": "application/json", "User-Agent": "rendeles-agent"})
        if r.status_code == 429:
            out["error"] = "A limit-lekérdezés átmenetileg túlterhelt, pár perc múlva újra próbálja."
            return out
        if r.status_code in (401, 403):
            out["error"] = "A Claude belépés lejárt vagy érvénytelen (futtasd egyszer a 'claude' parancsot)."
            return out
        r.raise_for_status()
        d = r.json()
    except Exception as e:  # noqa: BLE001
        out["error"] = f"Nem sikerült lekérdezni: {str(e)[:150]}"
        return out
    for key, label in LABELS.items():
        w = d.get(key)
        if isinstance(w, dict) and w.get("utilization") is not None:
            try:
                util = float(w["utilization"])
            except (TypeError, ValueError):
                continue
            out["windows"].append({"key": key, "label": label, "utilization": util,
                                   "resets_at": w.get("resets_at")})
    extra = d.get("extra_usage")
    if isinstance(extra, dict) and extra.get("is_enabled"):
        out["extra"] = {k: extra.get(k) for k in ("monthly_limit", "used_credits", "utilization")}
    out["ok"] = bool(out["windows"])
    if not out["ok"]:
        out["error"] = "A válasz nem tartalmazott limit-adatot."
    return out

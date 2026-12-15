"""Ügyfélnézet: a kezelőfelület csak-olvasható változata az interneten keresztül, jelszóval.

A feldolgozás továbbra is csak ezen a gépen fut. Az ügyfél egy linket és jelszót kap; a böngészőjében
ugyanazt látja (Rendelések, statisztika, éppen feldolgozott hívás, felvételek), de semmit nem indíthat el,
nem állíthat meg és nem módosíthat. A jelszó és a titkos kulcs a data/ugyfelnezet.json fájlban van.
"""
import hashlib
import hmac
import json
import secrets
import threading
from pathlib import Path

_state = {"cfg": {}, "root": Path("."), "data": None, "public_url": None, "tunnel_error": None}
_lock = threading.Lock()
COOKIE = "rv"


def configure(cfg: dict, root: Path):
    _state["cfg"] = ((cfg or {}).get("dashboard") or {}).get("remote") or {}
    _state["root"] = root


def enabled() -> bool:
    return bool(_state["cfg"].get("enabled"))


def allow_edit() -> bool:
    """Az ügyfél a linken át javíthatja-e az adatokat (dashboard.remote.allow_edit)."""
    return enabled() and bool(_state["cfg"].get("allow_edit"))


def _file():
    return _state["root"] / "data" / "ugyfelnezet.json"


def _data():
    with _lock:
        if _state["data"] is None:
            d = {}
            try:
                d = json.loads(_file().read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001
                pass
            pw = str(_state["cfg"].get("password") or d.get("password") or "")
            if not pw:
                # könnyen diktálható, de nem kitalálható jelszó (pl. "kapu-7342-sas")
                words = ["alma", "fenyo", "sas", "kapu", "rozsa", "hegy", "folyo", "csillag", "tulipan", "felho"]
                pw = f"{secrets.choice(words)}-{secrets.randbelow(9000) + 1000}-{secrets.choice(words)}"
            user = str(_state["cfg"].get("username") or d.get("username") or "ugyfel").strip()
            if d.get("password") != pw or d.get("username") != user or not d.get("secret"):
                # új név/jelszó -> a régi belépések érvénytelenek
                d = {"username": user, "password": pw, "secret": secrets.token_hex(32)}
                try:
                    _file().parent.mkdir(parents=True, exist_ok=True)
                    _file().write_text(json.dumps(d, ensure_ascii=False), encoding="utf-8")
                except Exception:  # noqa: BLE001
                    pass
            _state["data"] = d
        return _state["data"]


def _token():
    return hmac.new(_data()["secret"].encode(), b"ugyfelnezet", hashlib.sha256).hexdigest()


def check_cookie(header: str) -> bool:
    for part in (header or "").split(";"):
        k, _, v = part.strip().partition("=")
        if k == COOKIE and hmac.compare_digest(v, _token()):
            return True
    return False


def login(username: str, password: str):
    d = _data()
    u_ok = hmac.compare_digest((username or "").strip().lower().encode(), d["username"].lower().encode())
    p_ok = hmac.compare_digest((password or "").strip().encode(), d["password"].encode())
    if u_ok and p_ok:
        return True, f"{COOKIE}={_token()}; Path=/; Max-Age=31536000; HttpOnly; Secure; SameSite=Lax"
    return False, ""


def set_public_url(url, error=None):
    _state["public_url"], _state["tunnel_error"] = url, error


def public_info():
    """Csak a helyi felületnek: a link és a jelszó, amit az ügyfélnek el lehet küldeni."""
    if not enabled():
        return {"enabled": False}
    return {"enabled": True, "url": _state["public_url"], "username": _data()["username"],
            "password": _data()["password"],
            "method": _state["cfg"].get("method", ""), "error": _state["tunnel_error"]}


def login_page(error=False) -> str:
    return f"""<!DOCTYPE html><html lang="hu"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Rendelésrögzítő – belépés</title>
<style>body{{margin:0;min-height:100vh;display:grid;place-items:center;background:#f5f5f4;
font:14px/1.5 "Segoe UI",system-ui,-apple-system,sans-serif;color:#1c1917}}
.b{{background:#fff;border:1px solid #e7e5e4;border-radius:8px;padding:28px 30px;width:min(340px,90vw)}}
h1{{font-size:18px;margin:0 0 2px;font-weight:600}}p{{color:#78716c;margin:0 0 20px;font-size:13px}}
label{{display:block;font-size:12.5px;font-weight:600;color:#44403c;margin-bottom:4px}}
input{{width:100%;box-sizing:border-box;font:inherit;padding:8px 10px;border:1px solid #d6d3d1;border-radius:6px;margin-bottom:14px}}
input:focus{{outline:2px solid #1e3a5f33;border-color:#1e3a5f}}
button{{width:100%;font:inherit;font-weight:600;padding:9px;border:0;border-radius:6px;background:#1e3a5f;color:#fff;cursor:pointer}}
.e{{color:#b91c1c;font-size:13px;margin:-6px 0 12px}}</style></head><body>
<form class="b" method="post" action="/login"><h1>Rendelésrögzítő</h1>
<p>Élő nézet, csak megtekintés</p>
{'<div class="e">Hibás felhasználónév vagy jelszó.</div>' if error else ''}
<label for="u">Felhasználónév</label><input id="u" name="felhasznalo" autofocus autocomplete="username" autocapitalize="none">
<label for="p">Jelszó</label><input id="p" type="password" name="jelszo" autocomplete="current-password">
<button type="submit">Belépés</button></form></body></html>"""

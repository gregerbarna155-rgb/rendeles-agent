"""Kezelőfelület: helyi weboldal (csak ezen a gépen érhető el): http://localhost:8765

Az agent a háttérben elindítja; a Start menü 'Kezelőfelület' ikonja (RendelesAgent.exe --ui)
megnyitja a böngészőben. Ha az agent nem fut, a --ui saját maga szolgálja ki az adatokat
(csak megtekintés).
"""
import json
import logging
import os
import re
import sqlite3
import threading
import time
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import customers, remote, usage_limits
from .stats import STATS

log = logging.getLogger(__name__)
DEFAULT_PORT = 8765
_ROOT = Path(".")


def _cfg():
    return STATS.cfg or {}


def _info():
    cfg = _cfg()
    d = cfg.get("dashboard") or {}
    out = cfg.get("output") or {}
    gs = out.get("google_sheets") or {}
    ex = cfg.get("extraction") or {}
    tr = cfg.get("transcription") or {}
    g = cfg.get("gmail") or {}
    sheet_url = ""
    if gs.get("spreadsheet_id"):
        sheet_url = f"https://docs.google.com/spreadsheets/d/{gs['spreadsheet_id']}/edit"
    prov = (ex.get("provider") or "api").lower()
    model = ex.get("claude_cli_model", "haiku") if prov in ("claude_code", "claude_cli") else ex.get("model", "")
    info = {
        "sheet_url": sheet_url, "sheet_tab": gs.get("worksheet") or gs.get("worksheet_name") or "",
        "provider": prov, "model": model, "whisper": tr.get("local_model", ""),
        "poll": g.get("poll_interval_seconds", 60), "query": g.get("query", ""),
        "usd_huf": float(d.get("usd_huf", 330)), "keep_days": (cfg.get("runtime") or {}).get("keep_days", 7),
        "second_check": ex.get("second_check", True),
    }
    # Gmail engedély: tesztüzemű Google-projektnél 7 nap után lejár (a token fájl létrehozásától)
    tf = Path(g.get("token_file", "secrets/gmail_token.json"))
    if not tf.is_absolute():
        tf = _ROOT / tf
    if tf.exists() and d.get("google_oauth_testing", True):
        created = tf.stat().st_ctime
        info["gmail_expires"] = created + 7 * 86400
    # hangfájlok helye
    ad = Path((cfg.get("audio") or {}).get("download_dir", "data/audio"))
    if not ad.is_absolute():
        ad = _ROOT / ad
    try:
        files = [f for f in ad.iterdir() if f.is_file()]
        info["audio_files"] = len(files)
        info["audio_mb"] = round(sum(f.stat().st_size for f in files) / 1e6, 1)
    except OSError:
        info["audio_files"], info["audio_mb"] = 0, 0
    return info


def _audio_path(message_id: str):
    cfg = _cfg()
    ad = Path((cfg.get("audio") or {}).get("download_dir", "data/audio"))
    if not ad.is_absolute():
        ad = _ROOT / ad
    if not re.fullmatch(r"[\w-]+", message_id or "") or not ad.is_dir():
        return None
    for f in ad.glob(message_id + ".*"):
        if f.is_file():
            return f
    return None


_sync = {"obj": None, "tried": False}


_auth = {"t": 0.0, "v": None, "bg": False}


def _claude_auth():
    """Claude Code belépés állapota a felület figyelmeztető sávjához (agent.claude_auth, ha van); 60 mp-ig tárolva,
    a lekérdezés a háttérben fut, hogy a felület ne akadjon."""
    if time.time() - _auth["t"] > 60 and not _auth["bg"]:
        _auth["bg"] = True

        def run():
            try:
                from . import claude_auth
                _auth["v"] = claude_auth.status()
            except ImportError:
                _auth["v"] = None
            except Exception as e:  # noqa: BLE001
                _auth["v"] = {"telepitve": None, "belepve": None, "uzenet": str(e)[:200]}
            finally:
                _auth["t"], _auth["bg"] = time.time(), False
        threading.Thread(target=run, daemon=True).start()
    return _auth["v"]


def _claude_login():
    try:
        from . import claude_auth
        fn = getattr(claude_auth, "open_login", None)
        if fn:
            fn()
            _auth["t"] = 0.0
            return
    except ImportError:
        pass
    import subprocess
    import sys
    exe = Path(sys.executable).with_name("RendelesAgent.exe") if getattr(sys, "frozen", False) else None
    args = [str(exe), "--claude-belepes"] if exe and exe.exists() else [sys.executable, "-m", "agent.main", "--claude-belepes"]
    subprocess.Popen(args, cwd=str(_ROOT), creationflags=getattr(subprocess, "CREATE_NEW_CONSOLE", 0))
    _auth["t"] = 0.0


def _read_json(handler, limit=65536):
    n = int(handler.headers.get("Content-Length") or 0)
    if n <= 0 or n > limit:
        return {}
    return json.loads(handler.rfile.read(n).decode("utf-8"))


def _sheet_sync():
    """A Rendelések nézet a Google táblázatból olvas, ha az a kimenet (és az agent fut, mert annak van gspread-je)."""
    if _sync["tried"]:
        return _sync["obj"]
    _sync["tried"] = True
    cfg = _cfg()
    out = cfg.get("output") or {}
    d = cfg.get("dashboard") or {}
    if out.get("type", "google_sheets") != "google_sheets" or not d.get("orders_from_sheet", True):
        return None
    try:
        from .sheet_sync import SheetSync
        s = SheetSync(out.get("google_sheets") or {})
        if s.enabled:
            import gspread  # noqa: F401  (a csak-felület programban nincs, ott helyi adat marad)
            _sync["obj"] = s
    except Exception as e:  # noqa: BLE001
        log.info("Táblázat-szinkron nem elérhető: %s", e)
    return _sync["obj"]


def _marks(rows):
    """Kijavítva-jelölések rátétele a felületnek küldött sorokra."""
    try:
        from . import kijavitva
        return kijavitva.annotate(_ROOT, rows)
    except Exception as e:  # noqa: BLE001
        log.warning("Kijavítva-jelölések beolvasása nem sikerült: %s", e)
        return rows


def _orders(sync, q):
    """Rendelések (táblázatból vagy helyi adatból) a kijavítva-jelölésekkel; „kijavitva” szűrő is."""
    filt = q.get("filter", "")
    base_filt = "" if filt == "kijavitva" else filt
    if sync and q.get("source") != "local":
        out = sync.orders(STATS, q.get("since", ""), base_filt, q.get("q", ""), force=q.get("force") == "1")
    else:
        out = {"source": "local", "rows": STATS.orders(q.get("since", ""), base_filt, q.get("q", ""),
                                                       int(q.get("limit", 500)))}
    rows = _marks(out.get("rows") or [])
    if filt == "kijavitva":
        rows = [r for r in rows if r.get("kijavitva")]
    elif filt == "ellenorizendo":
        rows = [r for r in rows if r.get("flagged")]
    out["rows"] = rows
    return out


def _edit(body, forras):
    """Adatjavítás + (ha a kérés tartalmazza) a „Kijavítva?” jelölés mentése."""
    from . import edits
    mid, srow = body.get("message_id") or "", body.get("sheet_row")
    changes, old = body.get("changes") or {}, body.get("old") or {}
    sync = _sheet_sync()
    res = edits.apply(_ROOT, STATS, sync, mid, srow, changes, old, forras=forras) if changes else {"ok": True, "changed": 0}
    if "kijavitva" in body:
        from . import kijavitva
        cur = dict(old)
        cur.update({k: str(v).strip() for k, v in changes.items()})
        gs = ((_cfg().get("output") or {}).get("google_sheets") or {})
        res["kijavitva"] = kijavitva.set_mark(_ROOT, STATS, sync, mid, srow, cur, bool(body.get("kijavitva")),
                                              ki=forras, highlight=gs.get("highlight_uncertain", True))["kijavitva"]
    return res


def _retry(message_id: str) -> bool:
    if not STATS.db or not re.fullmatch(r"[\w-]+", message_id or ""):
        return False
    with STATS._lock:
        STATS.db.execute("DELETE FROM processed WHERE message_id=?", (message_id,))
        STATS.db.execute("UPDATE calls SET result='hiba', error='Újrapróbálásra jelölve' WHERE message_id=?",
                         (message_id,))
        STATS.db.commit()
    STATS.poll_now.set()
    return True


class Handler(BaseHTTPRequestHandler):
    server_version = "RendelesAgent"

    def log_message(self, *a):  # ne szemetelje a naplót
        pass

    def _send(self, code, body, ctype="application/json; charset=utf-8", extra=None):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False, default=str)
        if isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _local_only(self):
        """Helyi kérés: a gépen futó böngészőből / ablakból (nem alagúton át az internetről)."""
        host = (self.headers.get("Host") or "").split(":")[0]
        forwarded = any(self.headers.get(h) for h in ("X-Forwarded-For", "Cf-Connecting-Ip",
                                                      "Tailscale-Funnel-Request", "Forwarded", "X-Real-Ip"))
        return host in ("localhost", "127.0.0.1") and not forwarded

    def _same_origin(self):
        """Böngészős kérésnél az Origin a saját címünk legyen (más oldal ne küldhessen javítást)."""
        origin = self.headers.get("Origin")
        if not origin:
            return True
        return urlparse(origin).netloc.lower() == (self.headers.get("Host") or "").lower()

    def _viewer_ok(self):
        """Ügyfélnézet (távoli, csak olvasás): be van-e kapcsolva és be van-e jelentkezve (süti)."""
        if not remote.enabled():
            return False
        return remote.check_cookie(self.headers.get("Cookie", ""))

    def do_GET(self):
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        viewer = not self._local_only()
        if viewer:
            if not remote.enabled():
                return self._send(403, "Az ügyfélnézet nincs bekapcsolva.", "text/plain; charset=utf-8")
            if u.path == "/login":
                return self._send(200, remote.login_page(q.get("hiba") == "1"), "text/html; charset=utf-8")
            if not self._viewer_ok():
                if u.path.startswith("/api") or u.path == "/audio":
                    return self._send(401, {"error": "bejelentkezés szükséges"})
                return self._send(302, "", "text/plain", {"Location": "/login"})
            if u.path in ("/api/log",):
                return self._send(403, {"error": "ügyfélnézetben nem elérhető"})
        try:
            if u.path in ("/", "/index.html"):
                return self._send(200, PAGE, "text/html; charset=utf-8")
            if u.path == "/api/status":
                live = STATS.live()
                live["viewer"] = viewer
                live["viewer_edit"] = bool(viewer and remote.allow_edit())
                live["claude_down_until"] = getattr(STATS, "claude_down_until", 0) or 0
                live["limit_paused"] = getattr(STATS, "limit_paused", "") or ""
                live["limit_paused_until"] = getattr(STATS, "limit_paused_until", 0) or 0
                info = _info()
                if not viewer:
                    info["remote"] = remote.public_info()
                    info["claude_auth"] = _claude_auth()
                return self._send(200, {"live": live, "summary": STATS.summary(),
                                        "limits": usage_limits.get_cached(), "info": info})
            if u.path == "/api/limits":
                return self._send(200, usage_limits.fetch(force=q.get("force") == "1" and not viewer))
            if u.path == "/api/calls":
                rows = _marks(STATS.calls(int(q.get("limit", 100)), int(q.get("offset", 0)),
                                          q.get("filter", ""), q.get("q", "")))
                return self._send(200, rows)
            if u.path == "/api/orders":
                return self._send(200, _orders(_sheet_sync(), q))
            if u.path == "/api/eval":
                from . import evaluation
                return self._send(200, evaluation.aggregate(STATS, _ROOT, q.get("tipus", "nap"), q.get("kulcs", "")))
            if u.path == "/api/mails":
                return self._send(200, STATS.mail_view(int(q.get("limit", 50))))
            if u.path == "/api/customers":
                sync = _sheet_sync()
                if sync and q.get("source") != "local":
                    o = sync.orders(STATS, force=q.get("force") == "1")
                    items, meta = o["rows"], {k: v for k, v in o.items() if k != "rows"}
                else:
                    items, meta = STATS.orders(limit=1000000), {"source": "local"}
                res = customers.build(items, q.get("q", ""), q.get("seg", ""), q.get("sort", "utolso"),
                                      int(q.get("limit", 200)), int(q.get("offset", 0)), q.get("key", ""))
                res["meta"] = meta
                return self._send(200, res)
            if u.path == "/api/call":
                c = STATS.call(q.get("id", ""))
                if c:
                    c["has_audio"] = _audio_path(c["message_id"]) is not None
                    _marks([c])
                return self._send(200 if c else 404, c or {"error": "nincs ilyen hívás"})
            if u.path == "/api/log":
                return self._send(200, list(STATS.logbuf.lines))
            if u.path == "/audio":
                f = _audio_path(q.get("id", ""))
                if not f:
                    return self._send(404, {"error": "a hangfájl már nincs meg"})
                return self._send_file(f)
        except Exception as e:  # noqa: BLE001
            log.exception("Kezelőfelület hiba")
            return self._send(500, {"error": str(e)})
        return self._send(404, {"error": "nincs ilyen oldal"})

    def _send_file(self, f: Path):
        data = f.read_bytes()
        ctype = {".m4a": "audio/mp4", ".mp4": "audio/mp4", ".mp3": "audio/mpeg", ".wav": "audio/wav",
                 ".ogg": "audio/ogg"}.get(f.suffix.lower(), "application/octet-stream")
        rng = self.headers.get("Range")
        m = re.match(r"bytes=(\d*)-(\d*)", rng or "")
        if m and (m.group(1) or m.group(2)):
            start = int(m.group(1) or 0)
            end = int(m.group(2)) if m.group(2) else len(data) - 1
            end = min(end, len(data) - 1)
            part = data[start:end + 1]
            self.send_response(206)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Range", f"bytes {start}-{end}/{len(data)}")
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Content-Length", str(len(part)))
            self.end_headers()
            self.wfile.write(part)
            return
        self._send(200, data, ctype, {"Accept-Ranges": "bytes"})

    def do_POST(self):
        u0 = urlparse(self.path)
        if u0.path == "/login" and not self._local_only() and remote.enabled():
            n = int(self.headers.get("Content-Length") or 0)
            form = parse_qs(self.rfile.read(min(n, 4096)).decode("utf-8", "replace"))
            ok, cookie = remote.login((form.get("felhasznalo") or [""])[0], (form.get("jelszo") or [""])[0])
            if ok:
                return self._send(302, "", "text/plain", {"Location": "/", "Set-Cookie": cookie})
            time.sleep(1.5)  # találgatás lassítása
            return self._send(302, "", "text/plain", {"Location": "/login?hiba=1"})
        # Az ügyfél a linken át csak adatot javíthat (ha engedélyezve van), mást semmit.
        if (u0.path == "/api/edit" and not self._local_only() and remote.allow_edit()
                and self.headers.get("X-Rendeles") == "1" and self._viewer_ok() and self._same_origin()):
            if STATS.mode != "agent":
                return self._send(409, {"error": "A feldolgozó program most nem fut, a javítás nem menthető."})
            try:
                res = _edit(_read_json(self), "ugyfel")
            except Exception as e:  # noqa: BLE001
                log.warning("Adatjavítás (ügyfél) nem sikerült: %s", e)
                return self._send(400, {"error": str(e)[:300]})
            return self._send(200, res)
        # Csak a saját oldalunk hívhatja (más weboldal nem tud egyedi fejlécet küldeni előellenőrzés nélkül);
        # az ügyfélnézetből (internetről) más művelet nem indítható.
        if not self._local_only() or self.headers.get("X-Rendeles") != "1":
            return self._send(403, {"error": "tiltott"})
        u = urlparse(self.path)
        q = {k: v[0] for k, v in parse_qs(u.query).items()}
        if u.path == "/api/claude-login":
            try:
                _claude_login()
            except Exception as e:  # noqa: BLE001
                return self._send(500, {"error": f"A bejelentkezés nem indult el: {e}"})
            log.info("Claude-bejelentkezés indítva a kezelőfelületről")
            return self._send(200, {"ok": True})
        if STATS.mode != "agent" and u.path != "/api/limits":
            return self._send(409, {"error": "Az agent nem fut, ezért ez a gomb most nem működik."})
        if u.path == "/api/pause":
            STATS.set_paused(True)
            log.info("Szüneteltetve a kezelőfelületről")
        elif u.path == "/api/resume":
            STATS.set_paused(False)
            STATS.poll_now.set()
            log.info("Folytatás a kezelőfelületről")
        elif u.path == "/api/poll":
            STATS.poll_now.set()
        elif u.path == "/api/edit":
            try:
                res = _edit(_read_json(self), "felulet")
            except Exception as e:  # noqa: BLE001
                log.warning("Adatjavítás nem sikerült: %s", e)
                return self._send(400, {"error": str(e)[:300]})
            return self._send(200, res)
        elif u.path == "/api/eval-report":
            try:
                body = _read_json(self)
                from . import evaluation
                res = evaluation.report_async(STATS, _ROOT, _cfg(), body.get("tipus") or "nap", body.get("kulcs") or "")
            except Exception as e:  # noqa: BLE001
                return self._send(400, {"error": str(e)[:300]})
            log.info("Kiértékelés indítva a kezelőfelületről: %s %s", body.get("tipus"), body.get("kulcs"))
            return self._send(200, res)
        elif u.path == "/api/retry":
            if not _retry(q.get("id", "")):
                return self._send(400, {"error": "hibás azonosító"})
            log.info("Újrapróbálás kérve: %s", q.get("id"))
        else:
            return self._send(404, {"error": "nincs ilyen művelet"})
        return self._send(200, {"ok": True})


def start(port: int = DEFAULT_PORT, root: Path = Path("."), retry: bool = False):
    """Elindítja a kezelőfelületet egy háttérszálon. Ha a port foglalt: retry=True esetén a háttérben
    30 mp-enként újrapróbálja (pl. amíg egy csak-megtekintő ablak nyitva van), különben None."""
    global _ROOT
    _ROOT = root
    try:
        srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    except OSError as e:
        log.warning("A kezelőfelület nem indult el (port %s foglalt?): %s", port, e)
        if retry:
            def again():
                while True:
                    time.sleep(30)
                    try:
                        s2 = ThreadingHTTPServer(("127.0.0.1", port), Handler)
                    except OSError:
                        continue
                    s2.daemon_threads = True
                    threading.Thread(target=s2.serve_forever, daemon=True, name="kezelofelulet").start()
                    log.info("Kezelőfelület: http://localhost:%s", port)
                    return
            threading.Thread(target=again, daemon=True).start()
        return None
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True, name="kezelofelulet").start()
    log.info("Kezelőfelület: http://localhost:%s", port)
    return srv


def is_running(port: int = DEFAULT_PORT) -> bool:
    import urllib.request
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/log", timeout=2) as r:
            return r.status == 200
    except Exception:  # noqa: BLE001
        return False


PAGE = (Path(__file__).parent / "dashboard.html").read_text(encoding="utf-8") \
    if (Path(__file__).parent / "dashboard.html").exists() else "<h1>Hiányzik a dashboard.html</h1>"

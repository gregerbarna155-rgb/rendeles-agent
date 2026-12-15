"""Statisztika és élő állapot a kezelőfelülethez.

- A hívások adatai (idők, státusz, tokenek, költség) a state.sqlite 'calls' táblájába kerülnek.
- Az élő állapot (mit csinál éppen a program) memóriában van, a kezelőfelület ezt kérdezi le.
"""
import json
import logging
import sqlite3
import threading
import time
from collections import deque
from datetime import datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

STEPS = [
    ("letoltes", "Hangfelvétel letöltése"),
    ("atiras", "Beszédfelismerés (átirat)"),
    ("kinyeres", "MI adatkinyerés"),
    ("ellenorzes", "Második MI-ellenőrzés"),
    ("iras", "Táblázatba írás"),
]

# API-árak (USD / millió token) a költségbecsléshez, ha nem a Claude Code adja meg a költséget.
PRICES = {
    "haiku": (0.10, 0.50),
    "sonnet": (2.00, 10.00),
    "opus": (4.00, 20.00),
}

CALL_COLS = {
    "message_id": "TEXT PRIMARY KEY", "subject": "TEXT", "email_name": "TEXT",
    "started_at": "TEXT", "finished_at": "TEXT",
    "result": "TEXT",  # ok | hiba | folyamatban
    "statusz": "TEXT", "vevo_nev": "TEXT", "iranyitoszam": "TEXT", "telepules": "TEXT", "cim": "TEXT",
    "termek": "TEXT", "ar": "TEXT", "flagged": "INTEGER", "bizonytalan": "TEXT", "megjegyzes": "TEXT",
    "audio_seconds": "REAL", "device": "TEXT",
    "t_letoltes": "REAL", "t_atiras": "REAL", "t_kinyeres": "REAL", "t_ellenorzes": "REAL", "t_iras": "REAL",
    "t_total": "REAL",
    "in_tokens": "INTEGER", "out_tokens": "INTEGER", "cache_read": "INTEGER", "cache_write": "INTEGER",
    "cost_usd": "REAL", "claude_calls": "INTEGER", "model": "TEXT",
    "error": "TEXT", "audio_file": "TEXT", "review_file": "TEXT", "hang_url": "TEXT",
    "transcript": "TEXT", "data_json": "TEXT",
    "row_json": "TEXT",  # a táblázatba írt teljes sor (oszlopnév -> érték)
    "telefon": "TEXT", "javitva": "TEXT",
    "sheet_baseline": "TEXT",  # a sor tartalma a lapon az agent írása után: ehhez képest látszanak a kézi javítások
}


def _now():
    return datetime.now().isoformat(timespec="seconds")


class LogBuffer(logging.Handler):
    """Az utolsó naplósorok a kezelőfelület 'Napló' paneljéhez."""

    def __init__(self, n=200):
        super().__init__(logging.INFO)
        self.lines = deque(maxlen=n)
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s", "%H:%M:%S"))

    def emit(self, record):
        if record.name.startswith(("httpx", "urllib3", "googleapiclient")):
            return
        try:
            msg = self.format(record)
            self.lines.append({"lvl": record.levelname, "msg": msg[:600]})
        except Exception:  # noqa: BLE001
            pass


class Stats:
    def __init__(self):
        self.db = None
        self._lock = threading.RLock()
        self.version = ""
        self.mode = "agent"  # agent | csak_felulet
        self.started_at = time.time()
        self.paused = False
        self.poll_now = threading.Event()
        self.last_poll = None
        self.last_poll_ok = None
        self.last_poll_error = ""
        self.next_poll = None
        self.queue = 0
        self.matches = 0
        self.claude_down_until = 0.0
        self.limit_paused = ""  # a Claude-keret miatti automatikus szünet oka (üres = nincs)
        self.limit_paused_until = 0.0
        self._live = {}  # párhuzamos feldolgozás: üzenetazonosító -> {"call": rekord, "cur": élő állapot}
        self._tl = threading.local()  # melyik hívás tartozik az adott szálhoz
        self.device = ""
        self.cfg = {}
        self.logbuf = LogBuffer()
        self.pending = []  # sorban váró levelek (legrégebbi elöl): dict(id, subject, sender, date, attempts)
        self.skipped = deque(maxlen=200)  # kihagyott levelek (nem ránk tartozik / már a táblázatban)
        self._meta = {}  # Gmail fejlécek gyorsítótára (azonosító -> tárgy, feladó, dátum)

    # ---------- adatbázis ----------
    def _pause_file(self):
        return Path(self._db_path).parent / "szunet.json" if getattr(self, "_db_path", None) else None

    def set_paused(self, value: bool, by: str = "felulet"):
        """Szünet be/ki; fájlba is menti, így újraindítás / frissítés után is megmarad."""
        self.paused = bool(value)
        f = self._pause_file()
        if f:
            try:
                f.write_text(json.dumps({"paused": self.paused, "ts": _now(), "by": by}, ensure_ascii=False),
                             encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass

    def _restore_pause(self):
        f = self._pause_file()
        try:
            if f and f.exists():
                self.paused = bool(json.loads(f.read_text(encoding="utf-8")).get("paused"))
        except Exception:  # noqa: BLE001
            pass

    def open(self, path: str, cfg: dict = None):
        Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db_path = path
        self._restore_pause()
        self.cfg = cfg or {}
        self.db = sqlite3.connect(path, check_same_thread=False, timeout=30)
        self.db.row_factory = sqlite3.Row
        with self._lock:
            self.db.execute("CREATE TABLE IF NOT EXISTS calls (message_id TEXT PRIMARY KEY)")
            have = {r[1] for r in self.db.execute("PRAGMA table_info(calls)")}
            for col, typ in CALL_COLS.items():
                if col not in have:
                    self.db.execute(f"ALTER TABLE calls ADD COLUMN {col} {typ.replace(' PRIMARY KEY', '')}")
            self.db.execute("CREATE INDEX IF NOT EXISTS calls_started ON calls(started_at)")
            self.db.commit()

    def _save(self, rec: dict):
        if not self.db:
            return
        rec = {k: v for k, v in rec.items() if k in CALL_COLS}
        cols = ",".join(rec)
        q = ",".join("?" * len(rec))
        upd = ",".join(f"{k}=excluded.{k}" for k in rec if k != "message_id")
        with self._lock:
            self.db.execute(f"INSERT INTO calls({cols}) VALUES({q}) ON CONFLICT(message_id) DO UPDATE SET {upd}",
                            list(rec.values()))
            self.db.commit()

    # ---------- egy hívás életciklusa (szálanként) ----------
    def _slot(self):
        return self._live.get(getattr(self._tl, "mid", None))

    @property
    def _call(self):
        d = self._slot()
        return d["call"] if d else None

    @property
    def current(self):
        """Az ehhez a szálhoz tartozó hívás élő állapota (a felületnek: currents())."""
        d = self._slot()
        return d["cur"] if d else None

    def bind(self, fn):
        """fn-t úgy csomagolja, hogy egy másik szálban is ehhez a híváshoz számoljon (pl. párhuzamos MI-kérés)."""
        mid = getattr(self._tl, "mid", None)

        def run(*a, **k):
            old = getattr(self._tl, "mid", None)
            self._tl.mid = mid
            try:
                return fn(*a, **k)
            finally:
                self._tl.mid = old
        return run

    def note(self, text):
        c = self.current
        if c is not None:
            c["note"] = text or None

    def call_start(self, message_id, subject, email_name=""):
        call = {"message_id": message_id, "subject": subject, "email_name": email_name,
                      "started_at": _now(), "result": "folyamatban", "in_tokens": 0, "out_tokens": 0,
                      "cache_read": 0, "cache_write": 0, "cost_usd": 0.0, "claude_calls": 0, "error": None}
        cur = {"message_id": message_id, "subject": subject, "name": email_name,
               "started": time.time(), "step": None, "step_started": None, "done": {},
               "progress": None, "audio_seconds": None, "note": None}
        with self._lock:
            self._live[message_id] = {"call": call, "cur": cur}
        self._tl.mid = message_id
        self._save(call)

    def step(self, key):
        c = self.current
        if not c:
            return
        now = time.time()
        if c["step"] and c["step_started"]:
            c["done"][c["step"]] = round(now - c["step_started"], 1)
            if self._call is not None:
                self._call["t_" + c["step"]] = c["done"][c["step"]]
        c["step"], c["step_started"], c["progress"], c["note"] = key, now, None, None

    def progress(self, frac, audio_seconds=None):
        if self.current:
            self.current["progress"] = max(0.0, min(1.0, frac))
            if audio_seconds:
                self.current["audio_seconds"] = audio_seconds

    def set(self, **kw):
        if self._call is not None:
            self._call.update(kw)
        if self.current and "audio_seconds" in kw:
            self.current["audio_seconds"] = kw["audio_seconds"]

    def add_usage(self, in_tok=0, out_tok=0, cache_read=0, cache_write=0, cost=None, model=""):
        """Egy Claude-kérés token-felhasználása. cost=None esetén az árlistából becsül."""
        if cost is None:
            fam = next((k for k in PRICES if k in (model or "").lower()), "haiku")
            pin, pout = PRICES[fam]
            cost = (in_tok * pin + cache_write * pin * 1.25 + cache_read * pin * 0.1 + out_tok * pout) / 1e6
        c = self._call
        if c is None:
            return
        with self._lock:
            self._add(c, in_tok, out_tok, cache_read, cache_write, cost, model)

    @staticmethod
    def _add(c, in_tok, out_tok, cache_read, cache_write, cost, model):
        c["in_tokens"] += int(in_tok or 0)
        c["out_tokens"] += int(out_tok or 0)
        c["cache_read"] += int(cache_read or 0)
        c["cache_write"] += int(cache_write or 0)
        c["cost_usd"] += float(cost or 0)
        c["claude_calls"] += 1
        if model:
            c["model"] = model

    def call_end(self, ok: bool, data: dict = None, error: str = None, flagged=False, transcript=None):
        c, cur = self._call, self.current
        if c is None:
            return
        self.step(None)
        c["finished_at"] = _now()
        c["t_total"] = round(time.time() - cur["started"], 1) if cur else None
        c["result"] = "ok" if ok else "hiba"
        c["error"] = (str(error)[:1000] if error else None)
        c["flagged"] = 1 if flagged else 0
        if transcript is not None:
            c["transcript"] = transcript[:60000]
        if data:
            for k in ("statusz", "vevo_nev", "iranyitoszam", "telepules", "cim", "termek", "ar",
                      "bizonytalan", "megjegyzes"):
                if data.get(k) not in (None, ""):
                    c[k] = str(data.get(k))
            if not data.get("van_rendeles", True) and not c.get("statusz"):
                c["statusz"] = "Elutasítja"
            try:
                c["data_json"] = json.dumps({k: v for k, v in data.items() if not k.startswith("_atirat")},
                                            ensure_ascii=False, default=str)
            except Exception:  # noqa: BLE001
                pass
        self._save(c)
        with self._lock:
            self._live.pop(c["message_id"], None)
        self._tl.mid = None

    def call_abort(self):
        """Élő hívás eldobása rögzítés nélkül (pl. a Claude nem érhető el: a levél később újra sorra kerül)."""
        c = self._call
        if c is None:
            return
        with self._lock:
            self._live.pop(c["message_id"], None)
        self._tl.mid = None

    # ---------- lekérdezések a felülethez ----------
    def _q(self, sql, args=()):
        if not self.db:
            return []
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def summary(self):
        today = datetime.now().strftime("%Y-%m-%d")
        week = (datetime.now() - timedelta(days=7)).strftime("%Y-%m-%d")
        month = (datetime.now() - timedelta(days=30)).strftime("%Y-%m-%d")
        out = {}
        for name, since in (("ma", today), ("het", week), ("honap", month), ("osszes", "0000")):
            r = self._q("""SELECT COUNT(*) n,
                    SUM(result='ok') ok, SUM(result='hiba') hiba,
                    SUM(result='ok' AND statusz='Kérte') kerte,
                    SUM(result='ok' AND statusz='Elutasítja') elutasitja,
                    SUM(result='ok' AND statusz='Bizonytalan') bizonytalan,
                    SUM(result='ok' AND statusz='Egyeztetni') egyeztetni,
                    SUM(result='ok' AND flagged=1) ellenorizendo,
                    SUM(audio_seconds) audio_sec, AVG(CASE WHEN result='ok' THEN t_total END) avg_total,
                    AVG(CASE WHEN result='ok' THEN t_atiras END) avg_atiras,
                    AVG(CASE WHEN result='ok' THEN t_kinyeres END) avg_kinyeres,
                    SUM(in_tokens) in_tok, SUM(out_tokens) out_tok, SUM(cache_read) cache_read,
                    SUM(cache_write) cache_write, SUM(cost_usd) cost, SUM(claude_calls) claude_calls
                    FROM calls WHERE started_at >= ? AND result != 'folyamatban'""", (since,))[0]
            out[name] = {k: (v or 0) for k, v in r.items()}
        hours = self._q("""SELECT substr(started_at,12,2) h, COUNT(*) n,
                           SUM(statusz='Kérte') kerte FROM calls
                           WHERE started_at >= ? AND result!='folyamatban' GROUP BY h""", (today,))
        out["orankent"] = {r["h"]: {"n": r["n"], "kerte": r["kerte"] or 0} for r in hours}
        days = self._q("""SELECT substr(started_at,1,10) d, COUNT(*) n, SUM(statusz='Kérte') kerte,
                          SUM(cost_usd) cost FROM calls WHERE started_at >= ? AND result!='folyamatban'
                          GROUP BY d ORDER BY d""", (month,))
        out["naponta"] = days
        # utolsó egy óra üteme
        hour_ago = (datetime.now() - timedelta(hours=1)).isoformat(timespec="seconds")
        out["utolso_ora"] = self._q("SELECT COUNT(*) n FROM calls WHERE finished_at >= ?", (hour_ago,))[0]["n"]
        return out

    def calls(self, limit=100, offset=0, filt="", search=""):
        where, args = ["result != 'folyamatban'"], []
        if filt == "hiba":
            where.append("result='hiba'")
        elif filt == "ellenorizendo":
            where.append("result='ok' AND flagged=1")
        elif filt:
            where.append("statusz=?")
            args.append(filt)
        if search:
            where.append("(vevo_nev LIKE ? OR email_name LIKE ? OR telepules LIKE ? OR cim LIKE ? OR subject LIKE ?)")
            args += [f"%{search}%"] * 5
        args += [int(limit), int(offset)]
        return self._q(f"""SELECT message_id, subject, email_name, started_at, finished_at, result, statusz,
                vevo_nev, iranyitoszam, telepules, cim, termek, ar, flagged, bizonytalan, audio_seconds,
                t_total, t_atiras, t_kinyeres, in_tokens, out_tokens, cost_usd, error, device
                FROM calls WHERE {' AND '.join(where)} ORDER BY started_at DESC LIMIT ? OFFSET ?""", args)

    def orders(self, since="", filt="", search="", limit=500):
        """A Rendelések nézethez: minden sikeresen feldolgozott hívás a táblázatba írt teljes sorával."""
        where, args = ["result='ok'"], []
        if since:
            where.append("started_at >= ?")
            args.append(since)
        if filt == "ellenorizendo":
            where.append("flagged=1")
        elif filt:
            where.append("statusz=?")
            args.append(filt)
        if search:
            where.append("(vevo_nev LIKE ? OR email_name LIKE ? OR telepules LIKE ? OR cim LIKE ? OR telefon LIKE ? "
                         "OR iranyitoszam LIKE ? OR termek LIKE ? OR row_json LIKE ?)")
            args += [f"%{search}%"] * 8
        args.append(int(limit))
        rows = self._q(f"""SELECT message_id, started_at, statusz, vevo_nev, email_name, iranyitoszam, telepules, cim,
                telefon, termek, ar, flagged, bizonytalan, megjegyzes, audio_seconds, row_json, data_json, hang_url, javitva
                FROM calls WHERE {' AND '.join(where)} ORDER BY started_at DESC LIMIT ?""", args)
        for r in rows:
            for k in ("row_json", "data_json"):
                try:
                    r[k[:-5]] = json.loads(r.pop(k) or "{}")
                except Exception:  # noqa: BLE001
                    r[k[:-5]] = {}
            d = r.pop("data")
            r["dontes"] = {k: d.get(k) for k in ("operator_kerdes", "ugyfel_valasza", "valasz_idopont",
                                                 "valasz_jelentese", "ellenorizendo_reszek")}
            r["masodik"] = (d.get("_ellenorzes") or {}).get("dontes")
        self._attach_history(rows)
        return rows

    @staticmethod
    def customer_key(telefon, nev, irsz):
        digits = "".join(ch for ch in str(telefon or "") if ch.isdigit())
        if len(digits) >= 8:
            return "t" + digits[-9:]
        n = " ".join(str(nev or "").lower().split())
        return ("n" + n + "|" + str(irsz or "")) if n and n != "nem rendelte meg!" else ""

    @staticmethod
    def price_num(v):
        digits = "".join(ch for ch in str(v or "").split(",")[0] if ch.isdigit())
        return int(digits) if digits else 0

    def _attach_history(self, rows):
        """Ügyfél-előzmény (ugyanaz a telefonszám, vagy név + irányítószám): korábbi hívások, rendelések, összeg."""
        if not rows:
            return
        allr = self._q("""SELECT message_id, started_at, statusz, termek, ar, telefon, vevo_nev, iranyitoszam
                          FROM calls WHERE result='ok' ORDER BY started_at DESC""")
        by = {}
        for a in allr:
            k = self.customer_key(a["telefon"], a["vevo_nev"], a["iranyitoszam"])
            if k:
                by.setdefault(k, []).append(a)
        for r in rows:
            k = self.customer_key(r.get("telefon"), r.get("vevo_nev"), r.get("iranyitoszam"))
            r["ugyfel_kulcs"] = k
            hist = by.get(k, []) if k else []
            kerte = [h for h in hist if h["statusz"] == "Kérte"]
            r["elozmeny"] = {
                "hivasok": len(hist), "rendelesek": len(kerte),
                "osszeg": sum(self.price_num(h["ar"]) for h in kerte),
                "elso": hist[-1]["started_at"] if hist else None,
                "lista": [{"id": h["message_id"], "datum": h["started_at"], "statusz": h["statusz"],
                           "termek": h["termek"], "ar": h["ar"]} for h in hist[:12]],
            }

    def update_call(self, message_id, fields: dict):
        fields = {k: v for k, v in fields.items() if k in CALL_COLS and k != "message_id"}
        if not self.db or not fields:
            return
        with self._lock:
            self.db.execute(f"UPDATE calls SET {', '.join(k + '=?' for k in fields)} WHERE message_id=?",
                            [*fields.values(), message_id])
            self.db.commit()

    def call(self, message_id):
        r = self._q("SELECT * FROM calls WHERE message_id=?", (message_id,))
        return r[0] if r else None

    def cleanup(self, keep_days: float):
        """A régi hívások átiratát törli (a statisztika megmarad)."""
        if not self.db:
            return
        limit = (datetime.now() - timedelta(days=keep_days)).isoformat(timespec="seconds")
        with self._lock:
            self.db.execute("UPDATE calls SET transcript=NULL WHERE started_at < ? "
                            "AND transcript IS NOT NULL", (limit,))
            # félbemaradt (program leállt közben) sorok
            self.db.execute("UPDATE calls SET result='hiba', error='A program leállt feldolgozás közben' "
                            "WHERE result='folyamatban' AND started_at < ?",
                            ((datetime.now() - timedelta(hours=2)).isoformat(timespec="seconds"),))
            self.db.commit()

    # ---------- levélsor ----------
    def set_queue(self, ids, meta_fn=None, attempts_fn=None):
        """A feldolgozandó levelek sorrendje (legrégebbi elöl). A fejléceket csak egyszer kéri le levelenként."""
        items = []
        for n, mid in enumerate(ids):
            m = self._meta.get(mid)
            if meta_fn and (m is None or not m.get("subject")) and n < 2000:  # nagy hátraléknál csak az első 150 fejlécét kéri le körönként
                try:
                    m = meta_fn(mid) or {}
                except Exception:  # noqa: BLE001
                    m = {}
                self._meta[mid] = m
            it = {"id": mid, **(m or {})}
            if attempts_fn:
                try:
                    it["attempts"] = attempts_fn(mid)
                except Exception:  # noqa: BLE001
                    pass
            items.append(it)
        if len(self._meta) > 5000:
            keep = set(ids)
            self._meta = {k: v for k, v in self._meta.items() if k in keep}
        with self._lock:
            self.pending = items
            self.queue = len(items)

    def queue_pop(self, mid):
        with self._lock:
            self.pending = [p for p in self.pending if p["id"] != mid]
            self.queue = len(self.pending)

    def queue_skip(self, mid, subject, reason):
        m = self._meta.get(mid) or {}
        self.skipped.appendleft({"id": mid, "subject": subject or m.get("subject", ""), "sender": m.get("sender", ""),
                                 "date": m.get("date", ""), "reason": reason, "at": _now()})
        self.queue_pop(mid)

    def mail_view(self, done_limit=50):
        with self._lock:
            pend = list(self.pending)
        done = self._q("""SELECT message_id, subject, email_name, started_at, finished_at, result, statusz, vevo_nev,
                          t_total, error FROM calls WHERE result!='folyamatban' ORDER BY started_at DESC LIMIT ?""",
                       (int(done_limit),)) if self.db else []
        curs = self.currents()
        return {"current": curs[0] if curs else None, "currents": curs, "pending": pend, "done": done, "skipped": list(self.skipped)[:100],
                "paused": self.paused, "next_poll": self.next_poll, "last_poll": self.last_poll,
                "matches": self.matches, "now": time.time()}

    def currents(self):
        now = time.time()
        with self._lock:
            items = [dict(d["cur"]) for d in self._live.values()]
        for c in items:
            c["elapsed"] = round(now - c["started"], 1)
            c["step_elapsed"] = round(now - c["step_started"], 1) if c.get("step_started") else None
        return sorted(items, key=lambda c: c["started"])

    def live(self):
        curs = self.currents()
        cur = curs[0] if curs else None
        return {
            "version": self.version, "mode": self.mode, "uptime": round(time.time() - self.started_at),
            "paused": self.paused, "last_poll": self.last_poll, "last_poll_ok": self.last_poll_ok,
            "last_poll_error": self.last_poll_error, "next_poll": self.next_poll, "queue": self.queue,
            "matches": self.matches, "current": cur, "currents": curs, "device": self.device,
            "steps": STEPS, "now": time.time(),
        }


STATS = Stats()

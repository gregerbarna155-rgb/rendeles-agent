"""A Rendelések nézet adatai közvetlenül a Google táblázatból (csak olvasás, Claude nélkül).

Percenként egyszer beolvassa a munkalapot (egyetlen Sheets API hívás), így a táblázatban kézzel
beírt vagy javított adatok is megjelennek a felületen. A helyi adatokkal (döntő válasz, hangfelvétel,
ellenőrizendő jelzés) a Gmail üzenetazonosító oszlop köti össze.
"""
import logging
import re
import threading
import time
from datetime import datetime

log = logging.getLogger(__name__)
REFRESH_SECONDS = 60

# táblázat oszlopnév (kisbetűs, ékezetes) részlet -> belső mezőnév
COLS = [
    ("státusz", "statusz"), ("dátum", "datum"), ("ügyfél neve", "vevo_nev"), ("irányítószám", "iranyitoszam"),
    ("település", "telepules"), ("cím", "cim"), ("telefon", "telefon"), ("e-mail", "email"), ("termék", "termek"),
    ("ár", "ar"), ("megjegyzés", "megjegyzes"), ("rekord", "rekord"), ("kapcsolás", "kapcsolas"),
    ("gmail üzenet", "gmail_id"), ("checkbox", "checkbox"),
]


def _field(header: str):
    h = header.strip().lower()
    if h in ("cím", "ár"):
        return {"cím": "cim", "ár": "ar"}[h]
    for key, name in COLS:
        if key not in ("cím", "ár") and h.startswith(key):
            return name
    return None


def _parse_date(s: str):
    s = (s or "").strip()
    for fmt in ("%Y.%m.%d %H:%M:%S", "%Y.%m.%d %H:%M", "%Y.%m.%d.", "%Y.%m.%d", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%d", "%m/%d/%Y %H:%M:%S", "%m/%d/%Y"):
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            pass
    m = re.match(r"(\d{4})\D+(\d{1,2})\D+(\d{1,2})(?:\D+(\d{1,2}):(\d{2}))?", s)
    if m:
        try:
            return datetime(int(m.group(1)), int(m.group(2)), int(m.group(3)),
                            int(m.group(4) or 0), int(m.group(5) or 0))
        except ValueError:
            return None
    return None


class SheetSync:
    def __init__(self, gcfg: dict):
        self.gcfg = gcfg or {}
        self._ws = None
        self._lock = threading.Lock()
        self.data = None  # {"header": [...], "rows": [[...]], "gid": int}
        self.fetched_at = 0.0
        self.error = None
        self._bg = False

    @property
    def enabled(self):
        return bool(self.gcfg.get("spreadsheet_id") and self.gcfg.get("service_account_file"))

    def _worksheet(self):
        if self._ws is None:
            import gspread
            gc = gspread.service_account(filename=self.gcfg["service_account_file"])
            self._ws = gc.open_by_key(self.gcfg["spreadsheet_id"]).worksheet(self.gcfg.get("worksheet", "Rendelések"))
        return self._ws

    def fetch(self):
        with self._lock:
            try:
                ws = self._worksheet()
                vals = ws.get_all_values()
                self.data = {"header": vals[0] if vals else [], "rows": vals[1:], "gid": ws.id}
                self.fetched_at = time.time()
                self.error = None
            except Exception as e:  # noqa: BLE001
                self._ws = None
                self.error = f"A táblázat beolvasása nem sikerült: {str(e)[:200]}"
                log.warning(self.error)

    def get(self, force=False):
        """Friss adat: ha régebbi egy percnél, a háttérben újraolvassa (az első alkalommal megvárja)."""
        stale = time.time() - self.fetched_at > REFRESH_SECONDS
        if force or self.data is None:
            self.fetch()
        elif stale and not self._bg:
            self._bg = True

            def run():
                try:
                    self.fetch()
                finally:
                    self._bg = False
            threading.Thread(target=run, daemon=True).start()
        return self.data

    def orders(self, stats, since="", filt="", search="", force=False):
        """A táblázat sorai a felület kártyáinak formátumában, a helyi adatokkal kiegészítve."""
        data = self.get(force)
        out = {"source": "sheet", "fetched_at": self.fetched_at, "error": self.error, "rows": [],
               "sheet_url": f"https://docs.google.com/spreadsheets/d/{self.gcfg.get('spreadsheet_id')}/edit",
               "worksheet": self.gcfg.get("worksheet", "")}
        if not data:
            return out
        header = data["header"]
        fmap = [_field(h) for h in header]
        out["gid"] = data.get("gid")
        # helyi adatok (döntő válasz, hangfájl, ellenőrizendő) Gmail azonosító szerint
        local = {}
        for r in stats.orders(limit=100000):
            local[r["message_id"]] = r
        items = []
        for idx, vals in enumerate(data["rows"]):
            if not any(str(v).strip() for v in vals):
                continue
            row = {h: (vals[i] if i < len(vals) else "") for i, h in enumerate(header) if h}
            f = {}
            for i, name in enumerate(fmap):
                if name and i < len(vals) and name not in f:
                    f[name] = vals[i].strip()
            if not (f.get("vevo_nev") or f.get("telefon") or f.get("cim") or f.get("gmail_id")):
                continue
            loc = local.get(f.get("gmail_id", ""), {})
            dt = _parse_date(f.get("datum", ""))
            name = f.get("vevo_nev", "")
            if name.lower().startswith("nem rendelte"):
                name = loc.get("vevo_nev") or loc.get("email_name") or ""
            items.append({
                "message_id": loc.get("message_id") or "", "sheet_row": idx + 2,
                "started_at": dt.isoformat(timespec="seconds") if dt else (loc.get("started_at") or ""),
                "statusz": f.get("statusz", ""), "vevo_nev": name, "email_name": loc.get("email_name", ""),
                "iranyitoszam": f.get("iranyitoszam", ""), "telepules": f.get("telepules", ""),
                "cim": f.get("cim", ""), "telefon": f.get("telefon", ""), "termek": f.get("termek", ""),
                "ar": f.get("ar", ""), "megjegyzes": f.get("megjegyzes", ""),
                "flagged": loc.get("flagged") or (1 if "ellenőrizni" in f.get("megjegyzes", "").lower() else 0),
                "bizonytalan": loc.get("bizonytalan"), "audio_seconds": loc.get("audio_seconds"),
                "row": row, "dontes": loc.get("dontes") or {}, "javitva": loc.get("javitva"), "from_sheet": True, "local": bool(loc),
            })
        # ügyfél-előzmény a táblázat összes sorából (azonos telefonszám, vagy név + irányítószám)
        by = {}
        for it in items:
            k = stats.customer_key(it["telefon"], it["vevo_nev"], it["iranyitoszam"])
            it["ugyfel_kulcs"] = k
            if k:
                by.setdefault(k, []).append(it)
        for it in items:
            hist = sorted(by.get(it["ugyfel_kulcs"], []) if it["ugyfel_kulcs"] else [it],
                          key=lambda x: x["started_at"] or "", reverse=True)
            kerte = [h for h in hist if h["statusz"] == "Kérte"]
            it["elozmeny"] = {
                "hivasok": len(hist), "rendelesek": len(kerte),
                "osszeg": sum(stats.price_num(h["ar"]) for h in kerte),
                "elso": hist[-1]["started_at"] if hist else None,
                "lista": [{"id": h["message_id"], "datum": h["started_at"], "statusz": h["statusz"],
                           "termek": h["termek"], "ar": h["ar"], "sor": h["sheet_row"]} for h in hist[:12]],
            }
        # szűrés
        s = (search or "").lower().strip()
        res = []
        for it in items:
            if since and it["started_at"] and it["started_at"] < since:  # dátum nélküli sor mindig látszik
                continue
            if filt == "ellenorizendo" and not it["flagged"]:
                continue
            if filt and filt != "ellenorizendo" and it["statusz"] != filt:
                continue
            if s and s not in " ".join(str(v) for v in it["row"].values()).lower() \
                    and s not in (it["vevo_nev"] or "").lower():
                continue
            res.append(it)
        res.sort(key=lambda x: (x["started_at"] or "", x["sheet_row"]), reverse=True)
        out["rows"] = res
        out["total"] = len(items)
        dates = sorted(i["started_at"] for i in items if i["started_at"])
        out["first"], out["last"] = (dates[0], dates[-1]) if dates else (None, None)
        return out

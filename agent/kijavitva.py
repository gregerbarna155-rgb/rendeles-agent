"""„Kijavítva” jelölés: a kezelőfelületen (vagy az ügyfélnézetben) egy rendelést ellenőrzöttnek/kijavítottnak
lehet jelölni. Ilyenkor eltűnik róla a „pontosítani kell” jelzés, a felületen zöld lesz, és a Google
táblázatban is zöldre színeződik a sora (a sárga „ellenőrizendő” háttér helyett).

A jelölések a data/kijavitva.json fájlban vannak (kulcs: Gmail üzenetazonosító, ennek híján táblázatsor +
telefonszám). A helyi adatbázisban a hívás „ellenőrizendő” jelzése (flagged) is lekerül, így a számlálók és
a szűrők is ehhez igazodnak; a jelölés visszavonásakor az eredeti állapot visszaáll. Claude-ot nem hív.
"""
import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)
_lock = threading.Lock()

GREEN = {"red": 0.84, "green": 0.94, "blue": 0.85}    # halványzöld: kijavítva
YELLOW = {"red": 1.0, "green": 0.95, "blue": 0.6}     # ugyanaz, mint az „ellenőrizendő” sor színe
WHITE = {"red": 1.0, "green": 1.0, "blue": 1.0}


def _file(root) -> Path:
    return Path(root) / "data" / "kijavitva.json"


def load(root) -> dict:
    try:
        d = json.loads(_file(root).read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def _save(root, d: dict):
    f = _file(root)
    f.parent.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    tmp.replace(f)


def _digits(s):
    return re.sub(r"\D", "", str(s or ""))[-9:]


def key(message_id="", sheet_row=None, telefon="", nev="") -> str:
    """Gmail azonosító, ha van; különben táblázatsor + telefonszám (vagy név), hogy elcsúszott sorra ne kerüljön."""
    if message_id:
        return str(message_id)
    if not sheet_row:
        return ""
    who = _digits(telefon) or " ".join(str(nev or "").lower().split())
    return f"sor:{int(sheet_row)}:{who}"


def get(marks: dict, row: dict):
    return marks.get(key(row.get("message_id"), row.get("sheet_row"), row.get("telefon"), row.get("vevo_nev"))) \
        if marks else None


def annotate(root, rows):
    """A felületnek küldött sorokra ráteszi a jelölést (kijavitva), és leveszi róluk a pontosítandó jelzést."""
    marks = load(root)
    if not marks:
        return rows
    for r in rows or []:
        m = get(marks, r)
        if m:
            r["kijavitva"] = m
            r["flagged"] = 0
    return rows


def _find_row(sync, message_id, sheet_row, old):
    from .sheet_sync import _field
    with sync._lock:
        ws = sync._worksheet()
        vals = ws.get_all_values()
    header = vals[0] if vals else []
    fmap = [_field(h) for h in header]
    if message_id and "gmail_id" in fmap:
        gi = fmap.index("gmail_id")
        for i, r in enumerate(vals[1:], start=2):
            if gi < len(r) and r[gi].strip() == message_id:
                return ws, i, len(header)
    if sheet_row:
        i = int(sheet_row)
        if 2 <= i <= len(vals):
            r = vals[i - 1]
            for k in ("vevo_nev", "telefon"):
                if k in fmap and old.get(k):
                    j = fmap.index(k)
                    a = " ".join(str(r[j] if j < len(r) else "").split()).lower()
                    b = " ".join(str(old[k]).split()).lower()
                    if a != b and b not in a:
                        return ws, None, len(header)
            return ws, i, len(header)
    return ws, None, len(header)


def _color_row(sync, message_id, sheet_row, old, color) -> bool:
    if sync is None:
        return False
    try:
        from gspread.utils import rowcol_to_a1
        ws, row, ncols = _find_row(sync, message_id, sheet_row, old or {})
        if not row:
            log.info("Kijavítva-jelölés: a sort nem találom a táblázatban, a színezés kimarad")
            return False
        with sync._lock:
            ws.format(f"A{row}:{rowcol_to_a1(row, max(1, ncols))}", {"backgroundColor": color})
        return True
    except Exception as e:  # noqa: BLE001  (a színezés hibája ne akassza meg a jelölést)
        log.warning("A sor színezése nem sikerült: %s", e)
        return False


def set_mark(root, stats, sync, message_id: str, sheet_row, old: dict, value: bool, ki: str = "felulet",
             highlight: bool = True) -> dict:
    """value=True: kijavítottnak jelöli; False: visszavonja. old: a felületen látott adatok (név, telefon)."""
    old = old or {}
    k = key(message_id, sheet_row, old.get("telefon"), old.get("vevo_nev"))
    if not k:
        raise ValueError("Ehhez a sorhoz nem tudok jelölést menteni (nincs azonosítója).")
    call = stats.call(message_id) if message_id else None
    with _lock:
        marks = load(root)
        prev = marks.get(k)
        if value:
            if prev:
                return {"ok": True, "kijavitva": prev}
            was = int((call or {}).get("flagged") or 0) or int("ellenőrizni" in str(old.get("megjegyzes", "")).lower())
            rec = {"ts": datetime.now().isoformat(timespec="seconds"), "ki": ki, "volt_jelzes": was}
            marks[k] = rec
        else:
            if not prev:
                return {"ok": True, "kijavitva": None}
            rec = None
            marks.pop(k, None)
        _save(root, marks)
    if call:
        stats.update_call(message_id, {"flagged": 0 if value else int((prev or {}).get("volt_jelzes") or 0)})
    if value:
        colored = _color_row(sync, message_id, sheet_row, old, GREEN)
    else:
        colored = _color_row(sync, message_id, sheet_row, old,
                             YELLOW if (prev or {}).get("volt_jelzes") and highlight else WHITE)
    log.info("Rendelés %s (%s): %s", "kijavítottnak jelölve" if value else "kijavítva-jelölés visszavonva",
             "ügyfél, linken át" if ki == "ugyfel" else "felület", message_id or f"sor {sheet_row}")
    return {"ok": True, "kijavitva": rec, "sheet_colored": colored}

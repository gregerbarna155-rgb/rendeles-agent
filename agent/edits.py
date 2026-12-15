"""Adatjavítás a kezelőfelületről: visszaírás a Google táblázatba + helyi adatok + javítás-napló.

A napló (data/javitasok.jsonl) soronként egy módosított mező; a feldolgozó ebből tanulhat
(pl. a legutóbbi javításokat példaként adja a kinyerő/javító MI-nek). Claude-ot ez a modul nem hív.
"""
import json
import logging
import re
import threading
from datetime import datetime
from pathlib import Path

log = logging.getLogger(__name__)
_lock = threading.Lock()

# a felületen szerkeszthető mezők (belső név -> felirat)
FIELDS = {
    "vevo_nev": "Név", "iranyitoszam": "Irányítószám", "telepules": "Település", "cim": "Cím",
    "telefon": "Telefon", "email": "E-mail", "termek": "Termék", "ar": "Ár", "statusz": "Státusz",
    "megjegyzes": "Megjegyzés",
}
LOCAL_COLS = {"vevo_nev", "iranyitoszam", "telepules", "cim", "telefon", "termek", "ar", "statusz", "megjegyzes"}


def log_file(root: Path) -> Path:
    return Path(root) / "data" / "javitasok.jsonl"


def _norm(s):
    return " ".join(str(s or "").split()).lower()


def _snippet(transcript: str, value: str) -> str:
    """Az átirat 1-3 sora, ahol a (régi) érték vagy annak egy szava elhangzik."""
    if not transcript or not value:
        return ""
    lines = transcript.splitlines()
    words = [w for w in re.findall(r"\w{3,}", str(value)) if not w.isdigit() or len(w) >= 4]
    for i, ln in enumerate(lines):
        low = ln.lower()
        if str(value).lower() in low or any(w.lower() in low for w in words):
            return "\n".join(lines[max(0, i - 1):i + 2])[:600]
    return ""


def _sheet_value(field, v):
    if field == "ar":
        digits = re.sub(r"\D", "", str(v).split(",")[0])
        return int(digits) if digits else v
    if isinstance(v, str) and v[:1] in ("=", "@"):
        return "'" + v  # képlet-befecskendezés ellen (a javítás szövegként kerül a lapra)
    return v


def apply(root, stats, sync, message_id: str, sheet_row, changes: dict, old: dict, forras: str = "felulet") -> dict:
    """forras: felulet (a gépen, Barna) | ugyfel (az ügyfél a linken át). changes: {mező: új érték}; old: a felületen látott régi értékek (ellenőrzéshez és a naplóhoz)."""
    changes = {k: str(v).strip() for k, v in (changes or {}).items() if k in FIELDS}
    old = old or {}
    changes = {k: v for k, v in changes.items() if v != str(old.get(k, "") or "").strip()}
    if "statusz" in changes:
        from .learn import norm_status
        st = norm_status(changes["statusz"])
        if not st:
            raise ValueError("Ismeretlen státusz: csak Kérte, Egyeztetni, Bizonytalan, Elutasítja vagy "
                             "Időzített rendelés, Visszahívni lehet.")
        changes["statusz"] = st
    changes = {k: v[:500] for k, v in changes.items()}
    if not changes:
        return {"ok": True, "changed": 0}
    result = {"ok": True, "changed": len(changes), "sheet": None}

    # 1) Google táblázat
    if sync is not None:
        from .sheet_sync import _field
        with sync._lock:
            ws = sync._worksheet()
            vals = ws.get_all_values()
        header = vals[0] if vals else []
        fmap = [_field(h) for h in header]
        row_idx = None
        if message_id and "gmail_id" in fmap:
            gi = fmap.index("gmail_id")
            for i, r in enumerate(vals[1:], start=2):
                if gi < len(r) and r[gi].strip() == message_id:
                    row_idx = i
                    break
        if row_idx is None and sheet_row:
            i = int(sheet_row)
            if 2 <= i <= len(vals):
                r = vals[i - 1]
                # csak akkor írunk bele, ha a sor még ugyanaz (közben nem tolódtak el a sorok)
                ok = True
                for k in ("vevo_nev", "telefon"):
                    if k in fmap and old.get(k):
                        j = fmap.index(k)
                        if j < len(r) and _norm(r[j]) != _norm(old[k]) and _norm(old[k]) not in _norm(r[j]):
                            ok = False
                if ok:
                    row_idx = i
        if row_idx is None:
            raise RuntimeError("Nem találom ezt a sort a táblázatban (közben törölték vagy elmozdult?). "
                               "Frissítsd a listát, és próbáld újra.")
        from gspread.utils import rowcol_to_a1
        upd, missing = [], []
        for k, v in changes.items():
            if k not in fmap:
                missing.append(FIELDS[k])
                continue
            upd.append({"range": rowcol_to_a1(row_idx, fmap.index(k) + 1), "values": [[_sheet_value(k, v)]]})
        if upd:
            with sync._lock:
                ws.batch_update(upd, value_input_option="USER_ENTERED")
        result["sheet"] = {"row": row_idx, "missing": missing}
        try:
            sync.fetch()
        except Exception:  # noqa: BLE001
            pass

    # 2) helyi adatok (statisztika, Rendelések nézet, vásárló-előzmény)
    call = stats.call(message_id) if message_id else None
    if call:
        upd = {k: v for k, v in changes.items() if k in LOCAL_COLS}
        try:
            rowj = json.loads(call.get("row_json") or "{}")
        except Exception:  # noqa: BLE001
            rowj = {}
        if rowj:
            from .sheet_sync import _field
            for h in list(rowj):
                f = _field(h)
                if f in changes:
                    rowj[h] = changes[f]
            upd["row_json"] = json.dumps(rowj, ensure_ascii=False)
        try:
            prev = json.loads(call.get("javitva") or "{}")
        except Exception:  # noqa: BLE001
            prev = {}
        prev.update({k: {"regi": old.get(k, ""), "uj": v, "ts": datetime.now().isoformat(timespec="seconds"), "ki": forras}
                     for k, v in changes.items()})
        upd["javitva"] = json.dumps(prev, ensure_ascii=False)
        # a táblázat-figyelő (sheet_learn) ne vegye ezt még egyszer, táblázatban végzett javításnak
        try:
            base = json.loads(call.get("sheet_baseline") or "{}")
        except Exception:  # noqa: BLE001
            base = {}
        if base:
            from .sheet_sync import _field
            for h in list(base):
                f = _field(h)
                if f in changes:
                    base[h] = str(_sheet_value(f, changes[f]))
            upd["sheet_baseline"] = json.dumps(base, ensure_ascii=False)
        stats.update_call(message_id, upd)

    # 3) javítás-napló a tanuláshoz
    transcript = (call or {}).get("transcript") or ""
    now = datetime.now().isoformat(timespec="seconds")
    lines = []
    full_addr = None
    if any(k in changes for k in ("iranyitoszam", "telepules", "cim")):
        val = lambda k: changes.get(k, old.get(k, "")) or ""  # noqa: E731
        full_addr = ", ".join(x for x in (" ".join(x for x in (val("iranyitoszam"), val("telepules")) if x), val("cim")) if x)
    from .learn import append, status_context
    for k, v in changes.items():
        rec = {
            "ts": now, "message_id": message_id or "", "sheet_row": result["sheet"]["row"] if result["sheet"] else sheet_row,
            "mezo": k, "regi": str(old.get(k, "") or ""), "uj": v,
            "email_nev": (call or {}).get("email_name", ""), "forras": forras,
            **({"uj_cim_teljes": full_addr} if full_addr else {}),
        }
        if k == "statusz":  # a státusznál a döntő kérdés és válasz a hasznos példa, nem egy átirat-sor
            rec["dontes_kontextus"] = status_context(call)
        else:
            rec["atirat_reszlet"] = _snippet(transcript, old.get(k, "")) or _snippet(transcript, v)
        lines.append(rec)
    with _lock:
        append(root, lines)
    log.info("Adatjavítás (%s, %s): %s", "ügyfél, linken át" if forras == "ugyfel" else "felület", message_id or f"sor {sheet_row}",
             ", ".join(f"{FIELDS[k]}: „{old.get(k, '')}” → „{v}”" for k, v in changes.items()))
    return result

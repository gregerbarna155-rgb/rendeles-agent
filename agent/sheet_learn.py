"""Tanulás a közvetlenül a Google táblázatban végzett kézi javításokból.

Az agent minden sor írása után megjegyzi, mi áll a sorban a lapon (calls.sheet_baseline). Ez a modul
időnként (alapból 10 percenként, egyetlen Sheets API hívással) beolvassa a lapot, és ahol egy figyelt
mező (státusz, név, cím, telefon, termék, ár) azóta megváltozott, azt kézi javításnak veszi: beírja a
javítás-naplóba (data/javitasok.jsonl, forras: tablazat), ahonnan a következő hívásoknál példaként kerül
az MI elé (agent/learn.py). Claude-ot nem hív.

Csak az ezzel a verzióval (vagy később) írt sorokat figyeli, mert a régebbieknél nincs mihez hasonlítani.
A kezelőfelületen végzett javítás a sheet_baseline-t is frissíti, így azt nem veszi kétszer.
"""
import json
import logging
import re
import time
from datetime import datetime, timedelta

log = logging.getLogger(__name__)

TRACK = ("statusz", "vevo_nev", "iranyitoszam", "telepules", "cim", "telefon", "termek", "ar")
_state = {"last": 0.0, "sync": None}


def _norm(field: str, v) -> str:
    s = str(v if v is not None else "").strip()
    if s.startswith("'"):
        s = s[1:]
    if field in ("ar", "telefon", "iranyitoszam"):
        return re.sub(r"\D", "", s.split(",")[0] if field == "ar" else s)
    if field == "statusz":
        from .learn import norm_status
        return norm_status(s) or s.lower()
    return " ".join(s.split()).lower()


def _get_sync(cfg: dict):
    """A kezelőfelület táblázat-olvasója, ha van; különben egy saját (csak Google Sheets kimenetnél)."""
    try:
        from .dashboard import _sheet_sync
        s = _sheet_sync()
        if s is not None:
            return s
    except Exception:  # noqa: BLE001
        pass
    out = (cfg or {}).get("output") or {}
    if out.get("type", "google_sheets") != "google_sheets":
        return None
    if _state["sync"] is None:
        from .sheet_sync import SheetSync
        s = SheetSync(out.get("google_sheets") or {})
        _state["sync"] = s if s.enabled else False
    return _state["sync"] or None


def find_changes(header: list, rows: list, calls: list) -> list:
    """(hívás, sor száma, [(oszlop, mező, régi, új)], új baseline) a megváltozott sorokra."""
    from .sheet_sync import _field
    fmap = [_field(h) for h in header]
    if "gmail_id" not in fmap:
        return []
    gi = fmap.index("gmail_id")
    by_id = {}
    for idx, r in enumerate(rows):
        if gi < len(r) and str(r[gi]).strip():
            by_id.setdefault(str(r[gi]).strip(), (idx + 2, r))
    out = []
    for c in calls:
        hit = by_id.get(c.get("message_id") or "")
        if not hit:
            continue
        row_no, r = hit
        try:
            base = json.loads(c.get("sheet_baseline") or "{}")
        except Exception:  # noqa: BLE001
            continue
        diffs = []
        new_base = dict(base)
        for i, h in enumerate(header):
            f = fmap[i]
            if f not in TRACK or h not in base:
                continue
            cur = r[i] if i < len(r) else ""
            if not str(cur).strip():
                continue  # kiürített cella: nem javítás (pl. sor törlése, áthelyezése)
            if _norm(f, cur) == _norm(f, base[h]):
                continue
            diffs.append((h, f, str(base[h]), str(cur).strip()))
            new_base[h] = str(cur)
        if diffs:
            out.append((c, row_no, diffs, new_base))
    return out


def learn_from_sheet(root, stats, sync, days: int = 30) -> int:
    """Egy kör: a lap beolvasása és a változások naplózása. Visszaadja a talált javítások számát."""
    from .edits import FIELDS, LOCAL_COLS, _snippet
    from .learn import append, clean, norm_status, status_context
    if sync is None or stats is None or not getattr(stats, "db", None):
        return 0
    sync.fetch()
    data = sync.data
    if not data or not data.get("header"):
        return 0
    since = (datetime.now() - timedelta(days=days)).isoformat(timespec="seconds")
    calls = stats._q("SELECT message_id, sheet_baseline, data_json, transcript, email_name, javitva, row_json "
                     "FROM calls WHERE sheet_baseline IS NOT NULL AND started_at >= ?", (since,))
    found = find_changes(data["header"], data["rows"], calls)
    now = datetime.now().isoformat(timespec="seconds")
    n = 0
    for c, row_no, diffs, new_base in found:
        lines, upd = [], {"sheet_baseline": json.dumps(new_base, ensure_ascii=False)}
        try:
            prev = json.loads(c.get("javitva") or "{}")
        except Exception:  # noqa: BLE001
            prev = {}
        try:
            rowj = json.loads(c.get("row_json") or "{}")
        except Exception:  # noqa: BLE001
            rowj = {}
        changed = {f: uj for _, f, _, uj in diffs}
        full_addr = None
        if any(f in changed for f in ("iranyitoszam", "telepules", "cim")):
            from .sheet_sync import _field
            vals = {_field(h): v for h, v in new_base.items()}
            full_addr = ", ".join(x for x in (" ".join(x for x in (str(vals.get("iranyitoszam") or ""),
                                                                   str(vals.get("telepules") or "")) if x),
                                              str(vals.get("cim") or "")) if x)
        for h, f, regi, uj in diffs:
            rec = {"ts": now, "message_id": c["message_id"], "sheet_row": row_no, "mezo": f,
                   "regi": clean(regi, 500), "uj": clean(uj, 500), "email_nev": c.get("email_name") or "",
                   "forras": "tablazat"}
            if f == "statusz":
                rec["regi"], rec["uj"] = norm_status(regi) or rec["regi"], norm_status(uj) or rec["uj"]
                rec["dontes_kontextus"] = status_context(c)
            else:
                t = c.get("transcript") or ""
                rec["atirat_reszlet"] = _snippet(t, regi) or _snippet(t, uj)
            if full_addr and f in ("iranyitoszam", "telepules", "cim"):
                rec["uj_cim_teljes"] = full_addr
            lines.append(rec)
            prev[f] = {"regi": regi, "uj": uj, "ts": now, "ki": "tablazat"}
            if f in LOCAL_COLS:
                upd[f] = uj
            if h in rowj:
                rowj[h] = uj
        upd["javitva"] = json.dumps(prev, ensure_ascii=False)
        if rowj:
            upd["row_json"] = json.dumps(rowj, ensure_ascii=False)
        append(root, lines)
        stats.update_call(c["message_id"], upd)
        n += len(lines)
        log.info("Táblázatban javítva (%d. sor): %s", row_no,
                 ", ".join(f"{FIELDS.get(f, f)}: „{regi}” → „{uj}”" for _, f, regi, uj in diffs))
    return n


def auto(root, stats, cfg: dict):
    """A fő ciklusból hívva: learning.sheet_check_minutes percenként (alap 10; 0 = kikapcsolva) egy kör."""
    minutes = float(((cfg or {}).get("learning") or {}).get("sheet_check_minutes", 10) or 0)
    if minutes <= 0 or time.time() - _state["last"] < minutes * 60:
        return 0
    _state["last"] = time.time()
    try:
        return learn_from_sheet(root, stats, _get_sync(cfg))
    except Exception as e:  # noqa: BLE001
        log.warning("Táblázat-javítások figyelése nem sikerült: %s", e)
        return 0

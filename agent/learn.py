"""Tanulás a felületen végzett kézi javításokból (data/javitasok.jsonl, soronként egy módosított mező).

Formátum (a felület írja): {"ts","message_id","mezo","regi","uj","atirat_reszlet","email_nev","forras",
"uj_cim_teljes"?}. A javítások a következő hívásoknál példaként kerülnek a név/cím javító MI elé
("korábbi emberi javítások"), az azonos településről valók előre; a státuszjavítások a döntő kérdéssel és
válasszal együtt a kinyerő és a második ellenőrző MI elé.

Forrás (forras): felulet = a kezelőfelületen (ezen a gépen), ugyfel = az ügyfél a linken át,
tablazat = közvetlenül a Google táblázatban javítva (agent/sheet_learn.py veszi észre).
A beolvasott értékek rövidítve és egy sorba vonva kerülnek a kérésbe, a státusz csak a megengedett
értékek egyike lehet (hogy egy javításba írt szöveg ne utasíthassa az MI-t).
"""
import json
import logging
import os
import re
import threading
from pathlib import Path

log = logging.getLogger(__name__)
PATH = Path("data") / "javitasok.jsonl"  # a program mappájához képest (main: os.chdir(ROOT))
_cache = {"mtime": None, "rows": []}
_write_lock = threading.Lock()
NAME_ADDR = ("vevo_nev", "iranyitoszam", "telepules", "cim")
STATUSES = ("Kérte", "Egyeztetni", "Bizonytalan", "Elutasítja", "Időzített rendelés", "Visszahívni")
MAX_LEN = 200


def clean(v, n: int = MAX_LEN) -> str:
    """Egy sorba vont, rövidített szöveg (a promptba így kerül)."""
    return re.sub(r"\s+", " ", str(v or "")).strip()[:n]


def norm_status(v) -> str:
    """A megengedett státuszok egyike (kis/nagybetű, szóköz nem számít), különben üres."""
    s = clean(v, 40).lower()
    return next((x for x in STATUSES if x.lower() == s), "")


def status_context(call) -> str:
    """A hívás döntő párbeszéde a státuszjavítás mellé: az operátor rendelési kérdése, az ügyfél válasza
    és az átvételi válasz (a helyi adatokból, Claude-hívás nélkül)."""
    try:
        d = json.loads((call or {}).get("data_json") or "{}")
    except Exception:  # noqa: BLE001
        return ""
    v = d.get("_ellenorzes") if isinstance(d.get("_ellenorzes"), dict) else {}
    parts = []
    if d.get("operator_kerdes"):
        parts.append(f"kérdés: „{clean(d['operator_kerdes'], 120)}”")
    if d.get("ugyfel_valasza"):
        parts.append(f"válasz: „{clean(d['ugyfel_valasza'], 100)}”")
    if v.get("atveteli_valasz"):
        parts.append(f"átvétel: „{clean(v['atveteli_valasz'], 80)}”")
    if d.get("egyeztetes_oka") and d.get("egyeztetes_oka") != "nincs":
        parts.append(f"egyeztetés oka: {clean(d['egyeztetes_oka'], 40)}")
    return "; ".join(parts)[:400]


def append(root, lines: list):
    """Javítás-sorok (dict) hozzáfűzése a naplóhoz."""
    if not lines:
        return
    f = Path(root) / PATH
    with _write_lock:
        f.parent.mkdir(parents=True, exist_ok=True)
        with f.open("a", encoding="utf-8") as fh:
            fh.write("\n".join(json.dumps(x, ensure_ascii=False) for x in lines) + "\n")
            fh.flush()


def load_corrections(n: int = 500) -> list:
    """Az utolsó n javítás (gyorsítótárazva, a fájl változásakor újraolvasva)."""
    try:
        mt = os.path.getmtime(PATH)
    except OSError:
        return []
    if _cache["mtime"] != mt:
        rows = []
        try:
            with open(PATH, encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        r = json.loads(line)
                    except ValueError:
                        continue  # félig írt sor
                    if not isinstance(r, dict):
                        continue
                    r = {k: (clean(v, 600) if isinstance(v, str) else v) for k, v in r.items()}
                    if r.get("mezo") == "statusz":  # csak megengedett státusz kerülhet a promptba
                        r["regi"], r["uj"] = norm_status(r.get("regi")), norm_status(r.get("uj"))
                        if not r["uj"]:
                            continue
                    if str(r.get("regi", "")).strip() != str(r.get("uj", "")).strip():
                        rows.append(r)
        except OSError:
            return _cache["rows"][-n:]
        _cache.update(mtime=mt, rows=rows)
    return _cache["rows"][-n:]


def relevant(data: dict, email_text: str = "", k: int = 12, fields=NAME_ADDR) -> list:
    """A mostani híváshoz leginkább illő korábbi javítások (azonos település / irányítószám előre)."""
    rows = [r for r in load_corrections() if r.get("mezo") in fields]
    if not rows:
        return []
    zip_ = str(data.get("iranyitoszam", "") or "").strip()
    town = str(data.get("telepules", "") or "").strip().lower()

    def score(i_r):
        i, r = i_r
        full = f"{r.get('uj_cim_teljes', '')} {r.get('uj', '')} {r.get('regi', '')}".lower()
        same = (zip_ and zip_ in full) or (town and town in full)
        return (1 if same else 0, i)  # azonos hely előre, azon belül a legfrissebb

    best = sorted(enumerate(rows), key=score, reverse=True)[:k]
    return [r for _, r in best]


def prompt_block(data: dict, email_text: str = "", k: int = 12) -> str:
    rows = relevant(data, email_text, k)
    if not rows:
        return ""
    lines = []
    for r in rows:
        hely = f" [{r['uj_cim_teljes']}]" if r.get("uj_cim_teljes") and r.get("mezo") != "cim" else ""
        lines.append(f"- {r.get('mezo')}: „{clean(r.get('regi', ''))}” → „{clean(r.get('uj', ''))}”{clean(hely)}")
    return "\n".join(lines)


def status_examples(k: int = 12) -> str:
    """Kézzel átírt státuszok (pl. Egyeztetni -> Kérte) a döntő párbeszéddel, példaként a kinyerő és a második
    ellenőrző MI-nek. Hívásonként csak a legutolsó javítás számít; a döntő párbeszéddel rendelkezők előre."""
    last = {}
    for r in load_corrections():
        if r.get("mezo") == "statusz":
            last[r.get("message_id") or id(r)] = r
    rows = sorted(last.values(), key=lambda r: (1 if r.get("dontes_kontextus") else 0, r.get("ts") or ""))[-k:]
    out = []
    for r in rows:
        ctx = clean(r.get("dontes_kontextus"), 400)
        regi = f"„{r['regi']}” helyett " if r.get("regi") else ""
        out.append(f"- {regi}„{r['uj']}”" + (f" ({ctx})" if ctx else ""))
    return "\n".join(out)

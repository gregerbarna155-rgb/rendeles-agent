"""Tanulás a felületen végzett kézi javításokból (data/javitasok.jsonl, soronként egy módosított mező).

Formátum (a felület írja): {"ts","message_id","mezo","regi","uj","atirat_reszlet","email_nev","forras",
"uj_cim_teljes"?}. A javítások a következő hívásoknál példaként kerülnek a név/cím javító MI elé
("korábbi emberi javítások"), az azonos településről valók előre.
"""
import json
import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)
PATH = Path("data") / "javitasok.jsonl"  # a program mappájához képest (main: os.chdir(ROOT))
_cache = {"mtime": None, "rows": []}
NAME_ADDR = ("vevo_nev", "iranyitoszam", "telepules", "cim")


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
        lines.append(f"- {r.get('mezo')}: „{r.get('regi', '')}” → „{r.get('uj', '')}”{hely}")
    return "\n".join(lines)


def status_examples(k: int = 8) -> str:
    """Kézzel átírt státuszok (pl. Egyeztetni -> Kérte) példaként a kinyerő MI-nek."""
    rows = [r for r in load_corrections() if r.get("mezo") == "statusz"][-k:]
    out = []
    for r in rows:
        resz = str(r.get("atirat_reszlet", "") or "").replace("\n", " ")[:300]
        out.append(f"- „{r.get('regi', '')}” helyett „{r.get('uj', '')}”" + (f" (átirat: {resz})" if resz else ""))
    return "\n".join(out)

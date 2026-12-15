"""Magyar közterületnevek településenként (OpenStreetMap, az Overture Maps 2026-11-18 kiadásán keresztül).

Adat: agent/data/utcak.json.gz  {"Szigethalom": ["Ady Endre utca", ...], "Budapest 14": [...], ...}
Budapestnél kerületenként ("Budapest NN"; a kerület az irányítószám 2-3. jegye).
© OpenStreetMap-közreműködők, ODbL 1.0 (https://www.openstreetmap.org/copyright).
"""
import difflib
import gzip
import json
import logging
import re
import unicodedata

log = logging.getLogger(__name__)
_STREETS = None
_TYPES = (r"utca|út|útja|tér|tere|köz|sor|sétány|dűlő|tanya|lakótelep|liget|park|körút|fasor|major|"
          r"rakpart|udvar|kert|telep|határút|árok|lejtő|lépcső|ösvény|domb|hegy|sziget|zug")


def _load():
    global _STREETS
    if _STREETS is None:
        from .validate import _data_dir
        try:
            with gzip.open(_data_dir() / "utcak.json.gz", "rt", encoding="utf-8") as f:
                _STREETS = json.load(f)
        except Exception as e:  # noqa: BLE001 - a lista hiánya ne állítsa meg a feldolgozást
            log.warning("Utcalista nem tölthető be: %s", e)
            _STREETS = {}
    return _STREETS


def _fold(s: str) -> str:
    s = unicodedata.normalize("NFKD", (s or "").lower())
    return re.sub(r"[^a-z0-9 ]", "", "".join(c for c in s if not unicodedata.combining(c))).strip()


def streets_for(zip_: str = "", town: str = "") -> list:
    """Az irányítószámhoz / településhez tartozó közterületnevek."""
    st = _load()
    zip_ = re.sub(r"\D", "", str(zip_ or ""))
    if len(zip_) == 4 and zip_.startswith("1"):
        return st.get(f"Budapest {zip_[1:3]}", [])
    keys = []
    if zip_:
        from .validate import towns_for_zip
        keys += towns_for_zip(zip_)
    if town:
        keys.append(town.strip())
    out = []
    for k in dict.fromkeys(keys):
        if k in st:
            out += st[k]
        else:  # eltérő írásmód (pl. -hid / -híd)
            m = difflib.get_close_matches(k, list(st), n=1, cutoff=0.9)
            if m:
                out += st[m[0]]
    return list(dict.fromkeys(out))


def street_part(cim: str) -> str:
    """A cím közterület része (házszám nélkül): 'Szabadkai utca 52. 1/2' -> 'Szabadkai utca'."""
    m = re.match(r"\s*([^\d]+?)\s*(\d|$)", cim or "")
    return (m.group(1) if m else (cim or "")).strip(" ,.")


def _base(name: str) -> str:
    return re.sub(rf"\s+({_TYPES})\.?$", "", name.strip(), flags=re.I)


def candidates(heard: str, zip_: str = "", town: str = "", n: int = 5) -> list:
    """A hallott/gépelt utcanévhez legközelebbi valódi utcanevek: [(név, hasonlóság)]."""
    names = streets_for(zip_, town)
    h = _fold(_base(street_part(heard)))
    if not names or not h:
        return []
    scored = []
    for nm in names:
        b = _fold(_base(nm))
        r = max(difflib.SequenceMatcher(None, h, b).ratio(),
                difflib.SequenceMatcher(None, h.replace(" ", ""), b.replace(" ", "")).ratio())
        scored.append((nm, round(r, 2)))
    scored.sort(key=lambda x: -x[1])
    return [s for s in scored[:n] if s[1] >= 0.5]


def is_known(cim: str, zip_: str = "", town: str = "") -> bool:
    names = streets_for(zip_, town)
    sp = _fold(street_part(cim))
    return any(_fold(nm) == sp for nm in names)


def hint_lines(label: str, cim: str, zip_: str, town: str) -> list:
    """Segédadat a névjavító MI-nek."""
    names = streets_for(zip_, town)
    if not cim or not names:
        return []
    sp = street_part(cim)
    if is_known(cim, zip_, town):
        return [f"({label}) '{sp}' szerepel a település utcalistáján (OpenStreetMap)"]
    c = candidates(cim, zip_, town)
    if not c:
        return [f"({label}) '{sp}' NEM szerepel a település {len(names)} utcát tartalmazó listáján, "
                f"és hasonló sincs (lehet, hogy a lista hiányos)"]
    return [f"({label}) '{sp}' nincs pontosan a település utcalistáján; legközelebbi valódi utcák: "
            + ", ".join(f"{nm} ({r})" for nm, r in c)]

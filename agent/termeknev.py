"""Egységes termékmegnevezés a táblázatban.

A kampány termékeit a levél tárgyából veszi (pl. '... bejövő vonalon - Articsóka + Halkollagén - 9990-17990 ft ...'),
és az MI által írt szabad szöveges terméknevet erre az egységes alakra írja át:
  szimpla: 'Articsóka nektár + Halkollagén'
  dupla:   '2db Articsóka nektár + 2db Halkollagén'
Dupla, ha az MI szövegében '2 db' / 'dupla' áll, vagy az ár a kampány felső ára (a tárgyban '9990-17990 ft').
Ha a szöveg és az ár ellentmond (pl. '2 db Spray' 5 990 Ft-ért), a szöveg nem változik.
Ha az MI szövege nem a kampány termékeit nevezi meg, vagy 2-nél több darabról szól, a szöveg nem változik.

config.yaml (nem kötelező):
  termeknev:
    enabled: true
    dupla_elotag: "2db "
    nevek: {"Articsóka": "Articsóka nektár"}   # tárgybeli név -> táblázatba írt név
"""
import logging
import re
import unicodedata

log = logging.getLogger("agent")

ALAP_NEVEK = {"Articsóka": "Articsóka nektár"}


def _ekezet_nelkul(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", str(s or "").lower()) if unicodedata.category(c) != "Mn")


def kampany_termekek(subject: str) -> list:
    m = re.search(r"vonalon\s*-\s*([^-]+?)\s*-", subject or "", re.I)
    if not m:
        return []
    return [p.strip() for p in m.group(1).split("+") if p.strip()]


def ar_tartomany(subject: str) -> tuple:
    """A tárgyban '9990-17990 ft' -> ('9990', '17990'): szimpla és dupla ár."""
    m = re.search(r"\b(\d{4,5})\s*-\s*(\d{4,5})\s*ft\b", subject or "", re.I)
    return (m.group(1), m.group(2)) if m else ("", "")


def _kulcsszavak(termekek: list) -> list:
    """Minden termékhez a csak rá jellemző szavak (5 betűs tővel: 'fűzfa' illik a 'fűzfakéreg'-re is)."""
    szavak = [set(re.findall(r"\w+", _ekezet_nelkul(t))) for t in termekek]
    out = []
    for i, sz in enumerate(szavak):
        masok = set().union(*(s for j, s in enumerate(szavak) if j != i)) if len(szavak) > 1 else set()
        sajat = [w for w in sz if w not in masok and len(w) >= 4] or [w for w in sz if len(w) >= 4]
        out.append([w[:5] for w in sajat])
    return out


def _szerepel(kulcsok: list, szoveg: str) -> bool:
    return any(re.search(r"(?<!\w)" + re.escape(k), szoveg) for k in kulcsok)


def egysegesit(termek: str, ar: str, subject: str, cfg: dict = None) -> str:
    beall = (cfg or {}).get("termeknev") or {}
    if beall.get("enabled", True) is False:
        return termek
    termek = str(termek or "").strip()
    kamp = kampany_termekek(subject)
    if not termek or not kamp:
        return termek
    szoveg = _ekezet_nelkul(termek)
    if any(int(d) > 2 for d in re.findall(r"\b(\d+)\s*(?:db|darab|doboz|csomag)\b", szoveg)):
        return termek
    for kulcsok in _kulcsszavak(kamp):
        if not _szerepel(kulcsok, szoveg):
            return termek
    nevek = dict(ALAP_NEVEK)
    nevek.update(beall.get("nevek") or {})
    nevek_kis = {_ekezet_nelkul(k): v for k, v in nevek.items()}
    nevek_lista = [nevek_kis.get(_ekezet_nelkul(t), t) for t in kamp]
    ar_d = re.sub(r"\D", "", str(ar or "").split(",")[0])
    szoveg_dupla = bool(re.search(r"\b2\s*(?:db|darab|doboz|csomag)|\bdupla\b|\bket\s+(?:db|darab|doboz|csomag)",
                                  szoveg))
    also, felso = ar_tartomany(subject)
    if ar_d and ar_d in (also, felso) and (ar_d == felso) != szoveg_dupla:
        return termek  # a szöveg és az ár ellentmond egymásnak: marad, ahogy az MI írta
    dupla = szoveg_dupla or (bool(ar_d) and ar_d == felso)
    elotag = str(beall.get("dupla_elotag", "2db ")) if dupla else ""
    uj = " + ".join(elotag + n for n in nevek_lista)
    if uj != termek:
        log.info("Termék egységesítve: %s -> %s", termek, uj)
    return uj

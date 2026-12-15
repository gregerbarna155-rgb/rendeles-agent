"""A kinyert adatok utólagos ellenőrzése hivatalos listákkal.

- Település: a Magyar Posta irányítószám-listája alapján (agent/data/iranyitoszamok.json).
- Keresztnév: az MTA utónévjegyzéke alapján (agent/data/utonevek.txt).
- Hiányzó házszám, eltérés a levélben szereplő névtől.
A javításokat elvégzi, és amit nem tud biztosan, azt visszaadja ellenőrizendő megjegyzésként.
"""
import difflib
import json
import logging
import re
import sys
import unicodedata
from pathlib import Path

log = logging.getLogger(__name__)

_ZIP = None
_NAMES = None

# A leggyakoribb magyar utónevek (a vásárlók zöme idősebb): elhallásnál ezeket részesítjük előnyben,
# mert a teljes jegyzékben sok ritka, rövid név van, ami "közelebb" eshet (pl. Kirenc -> Kien helyett Ferenc).
COMMON = """László István József János Zoltán Sándor Ferenc Gábor Attila Péter Tamás Zsolt Tibor András
Csaba Imre Lajos György Balázs Gyula Mihály Károly Róbert Béla Dávid Dániel Ádám Krisztián Miklós Norbert
Bence Máté Pál Szabolcs Roland Gergely Antal Ákos Márton Levente Géza Árpád Jenő Ernő Dezső Kálmán Endre
Mária Erzsébet Katalin Ilona Éva Anna Zsuzsanna Margit Judit Ágnes Andrea Ildikó Erika Krisztina Irén
Eszter Edit Gabriella Márta Magdolna Julianna Mónika Anita Szilvia Piroska Rozália Terézia Valéria Etelka
Klára Gizella Ibolya Marianna Tímea Viktória Beáta Rita Nikolett Melinda Edina Csilla Zsófia Hajnalka
Erzsébet Jolán Aranka Teréz Borbála Emese Enikő Orsolya Dóra Réka Petra Kitti Henrietta Brigitta""".split()

# Gyakori becenevek (nincsenek az utónévjegyzékben, de valódi, kimondott nevek): ezeket nem "javítjuk"
# más névre (korábban pl. Pista -> Rita, Gyuri -> Gyula, Misi -> Miklós lett belőlük).
BECENEVEK = set("""Pista Pisti Feri Ferkó Laci Lacika Jóska Józsi Jancsi Jani Gyuri Gyurka Misi Miska Sanyi Sanyika
Lajcsi Lali Bandi Andris Tomi Tomika Pali Palika Peti Gabi Zoli Zolika Tibi Robi Csabi Attis Gazsi Dani Ádi Marci
Matyi Imi Karcsi Béci Jenci Öcsi Bözsi Manci Mancika Juci Jucika Kati Katica Kata
Erzsi Erzsike Marika Mari Mariska Zsuzsa Zsuzsi Ili Ilike Ica Icus Évi Évike Teri Terike Rózsi Rozi Juli Julcsi
Margó Manyi Annus Panni Klári Gizi Gizike Magdi Magdika Edus Ági Ágika Kriszti Szilvi Moni Niki
Ancsa Ancsi Bea Kriszta Reni Ani Eszti Pötyi Jolika Bori Vali Valika Irénke Piri Etus Teca Teci""".split())

# Elhallott keresztnév automatikus javítása a gyakori névre, ha egyértelmű:
# - nagyon hasonló (legalább AUTOFIX_RATIO, pl. Inre -> Imre 0,75; Erszébet -> Erzsébet 0,88), vagy
# - elég hasonló (legalább AUTOFIX_MIN) ÉS jóval jobban hasonlít rá, mint bármelyik másik gyakori névre
#   (AUTOFIX_MARGIN), pl. Kirenc -> Ferenc (0,67, a következő Bence 0,55), Tibó -> Tibor.
# Ha két név is szóba jön (pl. Ancsa: Anna 0,67 / Antal 0,6), nem cseréli, hanem javaslatot ír.
# A jegyzékben szereplő (valódi) nevekhez és a becenevekhez nem nyúl.
AUTOFIX_RATIO = 0.75
AUTOFIX_MIN = 0.6
AUTOFIX_MARGIN = 0.1


def best_common(base: str):
    """(legjobb gyakori név, hasonlóság) ha a javítás egyértelmű, különben (None, legjobb hasonlóság)."""
    scored = sorted(((difflib.SequenceMatcher(None, base, c).ratio(), c) for c in dict.fromkeys(COMMON)),
                    reverse=True)
    if not scored:
        return None, 0.0
    r1, c1 = scored[0]
    r2 = scored[1][0] if len(scored) > 1 else 0.0
    if r1 >= AUTOFIX_RATIO or (r1 >= AUTOFIX_MIN and r1 - r2 >= AUTOFIX_MARGIN):
        return c1, r1
    return None, r1


def _data_dir() -> Path:
    base = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent.parent))
    for p in (base / "agent" / "data", Path(__file__).resolve().parent / "data"):
        if p.exists():
            return p
    return Path(__file__).resolve().parent / "data"


def _load():
    global _ZIP, _NAMES
    if _ZIP is None:
        try:
            _ZIP = json.loads((_data_dir() / "iranyitoszamok.json").read_text(encoding="utf-8"))
        except Exception as e:  # a lista hiánya ne állítsa meg a feldolgozást
            log.warning("Irányítószám-lista nem tölthető be: %s", e)
            _ZIP = {}
        try:
            words = (_data_dir() / "utonevek.txt").read_text(encoding="utf-8").split()
            _NAMES = {w.strip(): w.strip() for w in words if w.strip()}
        except Exception as e:
            log.warning("Utónévlista nem tölthető be: %s", e)
            _NAMES = {}


def towns_for_zip(zip_: str) -> list:
    """Az irányítószámhoz tartozó település(ek) neve."""
    _load()
    t = _ZIP.get(str(zip_).strip(), [])
    return t if isinstance(t, list) else [t]


def _norm(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").lower()
    return "".join(c for c in s if c.isalnum())


def _fix_town(data: dict, notes: list):
    zip_ = re.sub(r"\D", "", str(data.get("iranyitoszam", "")))
    town = str(data.get("telepules", "")).strip()
    if not zip_:
        notes.append("hiányzik az irányítószám")
        return
    if len(zip_) != 4 or zip_ not in _ZIP:
        notes.append(f"ismeretlen irányítószám ({zip_})")
        return
    data["iranyitoszam"] = zip_
    towns = _ZIP[zip_]
    if any(_norm(t) == _norm(town) for t in towns):
        return
    if len(towns) == 1:
        new = towns[0]
    else:
        m = difflib.get_close_matches(town, towns, n=1, cutoff=0.0)
        new = m[0] if m else towns[0]
        notes.append(f"az irányítószámhoz több település tartozik ({', '.join(towns[:5])})")
    if town:
        log.info("Település javítva az irányítószám alapján: %s -> %s", town, new)
    data["telepules"] = new


def _given_base(w: str):
    """('Sándor', 'né') a 'Sándorné' szóból; ('Géza', 'né') a 'Gézáné' szóból; ('Imre', '') az 'Imre' szóból."""
    if w.lower().endswith("né") and len(w) > 4:
        base = w[:-2]
        if _NAMES and base not in _NAMES and base[-1:] in "áé":
            short = base[:-1] + {"á": "a", "é": "e"}[base[-1]]
            if short in _NAMES:
                base = short
        return base, w[-2:]
    return w, ""


def looks_like_name(s: str) -> bool:
    """Név-e a szöveg (2-4 nagybetűs szó, köztük ismert utónév), vagy operátor által begépelt beszédfoszlány."""
    _load()
    words = (s or "").split()
    return (2 <= len(words) <= 4 and all(w[:1].isupper() for w in words)
            and any(_given_base(w)[0] in _NAMES or _given_base(w)[0] in BECENEVEK for w in words))


def split_glued(word: str) -> str:
    """Összeírt név bontása: 'Baksándorné' -> 'Bak Sándorné', 'Kovácsistván' -> 'Kovács István'."""
    _load()
    base, suffix = _given_base(word)
    if base.capitalize() in _NAMES:  # maga is utónév (pl. Szilveszter, Jánosné)
        return word
    # Csak gyakori utónévre bontunk, és a vezetéknév legalább 2 betű (Bak, Kis, Ó...)
    for i in range(2, len(base) - 2):
        given = base[i:].capitalize()
        if given in COMMON:
            return f"{base[:i].capitalize()} {given}{suffix}"
    return word


def name_hints(name: str) -> list:
    """Segédadat a névjavító MI-nek: melyik szó ismert utónév, és mi a legközelebbi gyakori utónév."""
    _load()
    out = []
    parts = (name or "").split()
    if len(parts) == 1:
        sp = split_glued(parts[0])
        if sp != parts[0]:
            out.append(f"'{parts[0]}' összeírt névnek tűnik: {sp}")
    for w in parts[1:] if len(parts) > 1 else []:
        base, _ = _given_base(w)
        if base in _NAMES:
            out.append(f"'{base}' ismert utónév")
        elif base in BECENEVEK:
            out.append(f"'{base}' becenév (valódi, kimondott név: ne cseréld másik névre)")
        else:
            c = difflib.get_close_matches(base, COMMON, n=3, cutoff=0.5)
            out.append(f"'{base}' NEM ismert utónév" + (f"; legközelebbi gyakori: {'/'.join(c)}" if c else ""))
    return out


def _email_name_words(email_text: str) -> set:
    m = re.search(r"N[eé]v[ \t]*:[ \t]*([^\n]*)", email_text or "", re.I)
    return {w.strip(".,").lower() for w in (m.group(1).split() if m else [])}


def _fix_given_names(data: dict, notes: list, email_text: str = ""):
    name = str(data.get("vevo_nev", "")).strip()
    if not name or not _NAMES:
        return
    parts = name.split()
    if len(parts) == 1:
        sp = split_glued(parts[0])
        if sp != parts[0]:
            log.info("Összeírt név bontva: %s -> %s", parts[0], sp)
            data["vevo_nev"] = sp
            parts = sp.split()
    if len(parts) < 2:
        notes.append("nincs teljes név")
        return
    # Magyar névsorrend: vezetéknév elöl, utána keresztnév(ek). Asszonynév: "Kovács Istvánné".
    changed = False
    known = 0
    em_words = _email_name_words(email_text)
    for i in range(1, len(parts)):
        w = parts[i]
        base, suffix = _given_base(w)
        if base in _NAMES or base in BECENEVEK or w.lower() in em_words:
            known += 1  # ismert név, becenév, vagy a VCC levélben is pontosan így áll
            continue
        best, _ = best_common(base)
        cands = [best] if best else difflib.get_close_matches(base, list(_NAMES), n=1, cutoff=0.85)
        if cands:
            c = cands[0]
            if suffix and c[-1:] in "ae":  # Géza + né -> Gézáné
                c = c[:-1] + {"a": "á", "e": "é"}[c[-1]]
            parts[i] = c + suffix
            changed = True
            known += 1
            log.info("Keresztnév javítva: %s -> %s", w, parts[i])
        else:
            # előbb a gyakori nevek közül (Kirenc -> Ferenc), utána a teljes jegyzékből
            sugg = difflib.get_close_matches(base, COMMON, n=2, cutoff=0.6)
            sugg += [x for x in difflib.get_close_matches(base, list(_NAMES), n=3, cutoff=0.5) if x not in sugg]
            sugg = sugg[:3]
            if sugg:
                notes.append(f"furcsa keresztnév: {w} (talán {'/'.join(sugg)})")
    if changed:
        data["vevo_nev"] = " ".join(parts)
    if known == 0 and not any(n.startswith("furcsa keresztnév") for n in notes):
        notes.append("a keresztnév nem szerepel az utónévjegyzékben")


def _compare_email_name(data: dict, email_text: str, notes: list):
    m = re.search(r"N[eé]v[ \t]*:[ \t]*([^\n]*)", email_text or "", re.I)
    if not m:
        return
    em = m.group(1).strip()
    nm = str(data.get("vevo_nev", ""))
    if not em or not nm or len(em) > 60 or re.search(r"\w+\s*:", em):
        return
    # Csak akkor hasonlítjuk, ha a levélben tényleg név áll (az operátor néha beszédfoszlányt gépel be).
    if not looks_like_name(em):
        return
    ratio = difflib.SequenceMatcher(None, _norm(em), _norm(nm)).ratio()
    if ratio < 0.6:
        notes.append(f"levélben más név: {em}")


def validate(data: dict, email_text: str = "") -> list:
    """Helyben javítja a data-t; visszaadja az ellenőrizendő tételek listáját."""
    _load()
    notes = []
    if not data.get("van_rendeles", True):
        return notes
    _fix_town(data, notes)
    _fix_given_names(data, notes, email_text)
    _compare_email_name(data, email_text, notes)
    cim = str(data.get("cim", "")).strip()
    if not cim:
        notes.append("hiányzik a cím")
    elif not re.search(r"\d", cim):
        notes.append("hiányzik a házszám")
    return notes

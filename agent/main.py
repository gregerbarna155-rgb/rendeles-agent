"""Rendelésrögzítő agent: Gmail -> hangfájl -> átirat -> Claude kinyerés -> táblázat.

Futtatás:
  python -m agent.main                 folyamatos figyelés (nonstop)
  python -m agent.main --once          egy kör, aztán kilép
  python -m agent.main --test          teszt mód: kamu levél + kamu átirat, CSV-be ír
  python -m agent.main --test --real-claude   teszt mód, de a valódi Claude API-val
"""
import argparse
import logging
import os
import re
import signal
import sys
import time
from datetime import datetime
from logging.handlers import RotatingFileHandler
from pathlib import Path

import yaml

from . import audio
from .email_parse import ParsedEmail, parse_gmail_message, pick_audio_link, unwrap_tracking_link
from .sinks import make_sink
from .state import StateStore
from .stats import STATS

log = logging.getLogger("agent")
# Exe-ként (PyInstaller) a program mappája az exe mellett van, egyébként a forrás gyökere.
ROOT = (Path(sys.executable).resolve().parent if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parent.parent)
_stop = False


def setup_logging(log_dir: str):
    Path(log_dir).mkdir(parents=True, exist_ok=True)
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    fh = RotatingFileHandler(Path(log_dir) / "agent.log", maxBytes=5_000_000, backupCount=10, encoding="utf-8")
    fh.setFormatter(fmt)
    eh = RotatingFileHandler(Path(log_dir) / "hibak.log", maxBytes=5_000_000, backupCount=10, encoding="utf-8")
    eh.setLevel(logging.ERROR)
    eh.setFormatter(fmt)
    sh = logging.StreamHandler(sys.stdout)
    sh.setFormatter(fmt)
    for h in (fh, eh, sh, STATS.logbuf):
        root.addHandler(h)
    for noisy in ("googleapiclient", "urllib3", "httpx", "faster_whisper"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return yaml.safe_load(f)


def headers_for(cfg) -> list:
    cols = cfg["output"].get("columns")
    if cols:
        return [c["header"] for c in cols]
    h = ["Feldolgozva", "E-mail dátum", "Tárgy", "Feladó"]
    h += [f["label"] for f in cfg["extraction"]["fields"]]
    h += ["Van rendelés", "Ellenőrizendő", "Hangfájl link"]
    if cfg["extraction"].get("include_transcript", True):
        h.append("Átirat")
    h.append("Gmail azonosító")
    return h


def _email_date(pe: ParsedEmail, fmt: str) -> str:
    from email.utils import parsedate_to_datetime
    try:
        return parsedate_to_datetime(pe.date).astimezone().strftime(fmt)
    except Exception:
        return datetime.now().strftime(fmt)


def build_context(cfg, pe: ParsedEmail, data: dict, link: str, transcript: str) -> dict:
    """Minden érték, amire a config.yaml output.columns sablonjai hivatkozhatnak: {kulcs}."""
    fmt = cfg["output"].get("date_format", "%Y.%m.%d %H:%M:%S")
    ctx = {k: ("" if v is None else v) for k, v in data.items()}
    ctx.update(
        most=datetime.now().strftime(fmt), email_datum=_email_date(pe, fmt),
        targy=pe.subject, felado=pe.sender, gmail_id=pe.message_id,
        hang_url=link or "", atirat=transcript[:45000],
        van_rendeles_szoveg="igen" if data.get("van_rendeles", True) else "NEM",
    )
    megj, biz = str(ctx.get("megjegyzes", "")).strip(), str(ctx.get("bizonytalan", "")).strip()
    valasz = str(ctx.get("ugyfel_valasza", "") or "").strip().strip('"„”')
    kerdes = str(ctx.get("operator_kerdes", "") or "").strip().strip('"„”')
    ido = str(ctx.get("valasz_idopont", "") or "").strip().strip("[]")
    cimke = "Igen" if str(ctx.get("valasz_jelentese", "")).lower() == "igen" else "Válasz"
    bizonyitek = ""
    if valasz:
        bizonyitek = f"{cimke}{f' [{ido}]' if ido else ''}: " + (f"K: „{kerdes}” – " if kerdes else "") + f"V: „{valasz}”"
    parts = [bizonyitek, megj, f"Ellenőrizni: {biz}" if biz else ""]
    label = str(((cfg.get("rules") or {}).get("callback_label", "VISSZAHÍVNI")) or "").strip()
    if label and megj.upper().startswith(label.upper()):  # a visszahívás jelölése a cella elejére
        parts = [megj, bizonyitek, parts[2]]
    ctx["megjegyzes_es_ellenorzes"] = " | ".join(x for x in parts if x)
    # Szabályok a tárgy/levélszöveg alapján (config.yaml: output.rules)
    for name, rule in (cfg["output"].get("rules") or {}).items():
        src = ctx["targy"] if rule.get("source", "targy") == "targy" else pe.text
        val = rule.get("default", "")
        for pat, res in (rule.get("map") or {}).items():
            if re.search(pat, src, re.I):
                val = res
                break
        if rule.get("regex"):
            m = re.search(rule["regex"], src, re.I | re.S)
            val = m.group(1).strip() if m else val
        if rule.get("phone_hu") and val:
            d = re.sub(r"\D", "", val)
            val = "36" + d[2:] if d.startswith("06") else d
        ctx[name] = val
    for key, alt in (cfg["output"].get("fallbacks") or {}).items():
        if not str(ctx.get(key, "")).strip():
            ctx[key] = ctx.get(alt, "")
    return ctx


def _second_check_result(cfg, ex, transcript: str):
    """A második ellenőrzés eredménye (vagy None, ha ki van kapcsolva)."""
    tmp = {}
    run_second_check(cfg, ex, transcript, tmp)
    return tmp.get("_ellenorzes")


def run_second_check(cfg, ex, transcript: str, data: dict):
    """Második, független MI-ellenőrzés csak az átiratból: kérte-e az ügyfél a terméket."""
    if not (cfg.get("extraction") or {}).get("second_check", True) or not hasattr(ex, "verify"):
        return
    try:
        data["_ellenorzes"] = ex.verify(transcript)
        log.info("Második ellenőrzés: %s", data["_ellenorzes"].get("dontes"))
    except Exception as e:  # noqa: BLE001
        log.warning("Második ellenőrzés sikertelen: %s", e)
        data["_ellenorzes"] = {"dontes": "hiba", "indoklas": "a második ellenőrzés nem futott le"}


def decision_uncertain(cfg, data: dict) -> str:
    """Miért bizonytalan a rendelési döntés (üres szöveg = nem bizonytalan). Ilyenkor egy erősebb modell dönt újra.
    Bizonytalan: a modell szerint a válasz nem egyértelmű, a státusz Bizonytalan, a második ellenőrzés nem
    egyértelmű / nem futott le, vagy a két független döntés ellentmond egymásnak. A config
    extraction.decision_escalation_on listájában megadott egyeztetési okok (pl. 'átvétel kétes') is ide számítanak."""
    if "valasz_jelentese" not in data:  # csak-levél (MI nélküli) kitöltés: nincs mit újradönteni
        return ""
    jel = str(data.get("valasz_jelentese", "") or "").strip().lower()
    st = str(data.get("statusz", "") or "").strip().lower()
    v = data.get("_ellenorzes")
    dontes = str((v or {}).get("dontes", "") or "").strip().lower() if isinstance(v, dict) else ""
    if jel not in ("igen", "nem"):
        return f"a válasz jelentése: {jel or 'üres'}"
    if st == "bizonytalan":
        return "a státusz Bizonytalan"
    if isinstance(v, dict):
        if dontes not in ("igen", "nem"):
            return f"a második ellenőrzés: {dontes or 'üres'}"
        if dontes != jel:
            return f"ellentmondás: kinyerés '{jel}', második ellenőrzés '{dontes}'"
    okok = [str(x).strip().lower() for x in ((cfg.get("extraction") or {}).get("decision_escalation_on") or [])]
    oka = str(data.get("egyeztetes_oka", "") or "").strip().lower()
    if st == "egyeztetni" and oka and oka in okok:
        return f"egyeztetés oka: {oka}"
    return ""


def escalate_decision(cfg, ex, transcript: str, pe, data: dict) -> dict:
    """Ha a rendelési döntés bizonytalan, a kinyerést és a második ellenőrzést egy erősebb modellel
    (alapból Opus) megismétli, és annak eredményét használja. Hiba esetén az első döntés marad."""
    if not hasattr(ex, "escalation_model"):
        return data
    why = decision_uncertain(cfg, data)
    if not why:
        return data
    try:
        model = ex.escalation_model()
    except Exception as e:  # noqa: BLE001
        log.warning("Rendelési döntés: az erősebb modell nem érhető el (%s), az első döntés marad", e)
        return data
    if not model:
        return data
    log.info("Rendelési döntés bizonytalan (%s): továbbadom: %s", why, model)
    try:
        STATS.note(f"bizonytalan döntés, {model} dönt újra")
    except Exception:  # noqa: BLE001
        pass
    try:
        from concurrent.futures import ThreadPoolExecutor
        second = (cfg.get("extraction") or {}).get("second_check", True) and hasattr(ex, "verify")
        with ThreadPoolExecutor(max_workers=2) as px:
            f_data = px.submit(STATS.bind(ex.extract), transcript, pe.text, pe.subject, model=model)
            f_chk = px.submit(STATS.bind(ex.verify), transcript, model=model) if second else None
            new = f_data.result()
            chk = f_chk.result() if f_chk else None
    except Exception as e:  # noqa: BLE001
        log.warning("Rendelési döntés: a(z) %s nem tudott dönteni (%s), az első döntés marad", model, e)
        return data
    if chk is not None:
        new["_ellenorzes"] = chk
    elif data.get("_ellenorzes") is not None:
        new["_ellenorzes"] = data["_ellenorzes"]
    new["_dontes_modell"] = model
    new["_elso_dontes"] = {"statusz": data.get("statusz", ""), "valasz_jelentese": data.get("valasz_jelentese", ""),
                           "ellenorzes": (data.get("_ellenorzes") or {}).get("dontes", ""), "ok": why}
    log.info("Rendelési döntés (%s): %s / %s -> %s / %s", model, data.get("statusz"), data.get("valasz_jelentese"),
             new.get("statusz"), new.get("valasz_jelentese"))
    return new


def run_refine(cfg, ex, transcript: str, email_text: str, data: dict):
    """Név/cím javítás egy erősebb modellel (csak ha van rendelés). Hiba esetén marad az első kinyerés."""
    ecfg = cfg.get("extraction") or {}
    if not ecfg.get("refine", True) or not hasattr(ex, "refine_ask") or not data.get("van_rendeles", True):
        return
    if str(data.get("valasz_jelentese", "")).strip().lower() == "nem":
        return
    try:
        from .refine import refine
        refine(ex, transcript, email_text, data)
    except Exception as e:  # noqa: BLE001
        log.warning("Név/cím javítás sikertelen, az első kinyerés marad: %s", e)


def _norm_txt(t: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", (t or "").lower())).strip()


def quote_in_transcript(quote: str, transcript: str) -> bool:
    """Tényleg elhangzott-e az idézet (ne kitalált szöveg legyen)."""
    import difflib
    q, t = _norm_txt(quote), _norm_txt(transcript)
    if not q or not t:
        return False
    if q in t:
        return True
    n = len(q)
    best = 0.0
    step = max(1, n // 4)
    for i in range(0, max(1, len(t) - n + 1), step):
        best = max(best, difflib.SequenceMatcher(None, q, t[i:i + n]).ratio())
        if best >= 0.85:
            return True
    return False


def _digits(x) -> str:
    return re.sub(r"\D", "", str(x or "").split(",")[0])


def _address_complete(data: dict) -> bool:
    cim = str(data.get("cim", "") or "").strip()
    return bool(str(data.get("iranyitoszam", "")).strip() and str(data.get("telepules", "")).strip()
                and cim and re.search(r"\d", cim) and re.search(r"[A-Za-zÁÉÍÓÖŐÚÜŰáéíóöőúüű]{3}", cim))


_ADDR_WORD = re.compile(r"c[ií]m|h[aá]zsz[aá]m|emelet|ajt[oó]|telep[uü]l[eé]s", re.I)
_MISSING = re.compile(r"hi[aá]ny|egyeztet|nem hangzott|meger[oő]s[ií]t|nincs megadva|pontos[ií]t|ellen[oő]riz", re.I)


def _is_addr_missing_note(p: str) -> bool:
    return bool(_ADDR_WORD.search(p) and _MISSING.search(p))


def _strip_addr_notes(text: str) -> str:
    """A 'hiányzik/egyeztetni a címet' típusú megjegyzések törlése (ha a cím valójában teljes).
    Az eltérést leíró tételek (pl. 'házszám: felvételen 12, levélben 21') megmaradnak."""
    parts = [p.strip() for p in re.split(r";\s*", text or "")]
    return "; ".join(p for p in parts if p and not _is_addr_missing_note(p))


def _add_note(data: dict, note: str):
    megj = str(data.get("megjegyzes", "") or "").strip()
    if note.lower() not in megj.lower():
        data["megjegyzes"] = "; ".join(x for x in [megj, note] if x)


def _use_verified_quotes(data: dict, transcript: str, v: dict):
    """Ha az első kinyerés idézete nem található az átiratban, de a második ellenőrzésé igen, azt használjuk."""
    if not transcript or not v:
        return
    for key in ("operator_kerdes", "ugyfel_valasza"):
        mine, theirs = str(data.get(key, "") or ""), str(v.get(key, "") or "")
        if theirs and not quote_in_transcript(mine, transcript) and quote_in_transcript(theirs, transcript):
            data[key] = theirs
            if key == "ugyfel_valasza" and v.get("valasz_idopont"):
                data["valasz_idopont"] = v["valasz_idopont"]


_NO_CONFLICT = re.compile(r"^\W*(nincs|nem volt|nem áll fenn|-|–|n/a)\b[^.;]*\W*$", re.I)


def _conflict_text(v: dict) -> str:
    """A második ellenőrzés ár-/darab-ellentmondása; üres, ha nincs (a modell néha azt írja bele, hogy 'nincs
    ellentmondás' - ez nem ellentmondás)."""
    t = str((v or {}).get("ar_ellentmondas", "") or "").strip()
    return "" if not t or _NO_CONFLICT.match(t) else t


def _status_guard(data: dict, cfg: dict = None):
    _status_guard_core(data, cfg)
    _nem_kerte(data, cfg)


def _robot_callback(data: dict) -> bool:
    return (str(data.get("egyeztetes_oka", "") or "").strip().lower() == "visszahívás/időpont"
            or bool(_CALLBACK.search(str(data.get("megjegyzes", "") or ""))))


def _nem_kerte(data: dict, cfg: dict = None):
    """A felhasználó szabálya (2026-12-16, módosítva 2026-12-17): ha a felvétel megszakad, ha az ügyfél nem
    erősíti meg az átvételt, vagy ha a cím el sem hangzik, a hívás Egyeztetni státuszt kap (2026-12-17 előtt
    Elutasítja volt), az ok a Megjegyzés elején ('EGYEZTETNI: <ok>'). Csak a második ellenőrzés kifejezett
    jelzése alapján, és nem azoknál, ahol a robot visszahívást ígért (azok VISSZAHÍVNI jelölést kapnak).
    config: rules.nem_kerte_szabaly: false kikapcsolja (akkor nincs okjelölés)."""
    rules = (cfg or {}).get("rules") or {}
    if not rules.get("nem_kerte_szabaly", True) or "valasz_jelentese" not in data:
        return
    st = str(data.get("statusz", "") or "").strip().lower()
    if st not in ("egyeztetni", "bizonytalan") or _robot_callback(data):
        return
    v = data.get("_ellenorzes") or {}
    okok = []
    if v.get("felvetel_megszakad") is True:
        okok.append("a felvétel megszakad")
    atv = str(v.get("atvetel", "") or "").strip().lower()
    if atv and atv != "igen":
        valasz = str(v.get("atveteli_valasz", "") or "").strip()
        okok.append("az átvételt nem erősítette meg" + (f" ({atv}" + (f": „{valasz[:60]}”" if valasz else "") + ")"))
    if str(v.get("cim_elhangzott", "") or "").strip().lower() == "nem" and not _address_complete(data):
        okok.append("a cím nem hangzott el")
    if not okok:
        return
    log.info("Egyeztetni (%s): %s -> Egyeztetni", "; ".join(okok), data.get("statusz"))
    data["statusz"] = "Egyeztetni"
    # a hallott név, cím, termék és ár maradjon a sorban (ne "Nem rendelte meg!" kerüljön a név helyére)
    data["van_rendeles"] = True
    megj = str(data.get("megjegyzes", "") or "").strip()
    data["megjegyzes"] = "; ".join(x for x in ["EGYEZTETNI: " + "; ".join(okok), megj] if x)


def _status_guard_core(data: dict, cfg: dict = None):
    """'Kérte' csak bizonyított igen esetén: az operátor rendelési kérdése és az ügyfél igenje szó szerint
    elhangzott, a független második ellenőrzés is igent mond, és az átvételi kérdésre is van válasz.
    Ha minden rendben van, és csak a modell gondolta hiányosnak a (valójában teljes) címet: Kérte."""
    if "valasz_jelentese" not in data:  # pl. csak-levél (email_only) mód
        return
    transcript = data.get("_atirat", "")
    v = data.get("_ellenorzes") or {}
    _use_verified_quotes(data, transcript, v)
    st = str(data.get("statusz", "") or "").strip()
    jel = str(data.get("valasz_jelentese", "") or "").strip().lower()
    val = str(data.get("ugyfel_valasza", "") or "").strip()
    kerdes = str(data.get("operator_kerdes", "") or "").strip()
    v_dontes = str(v.get("dontes", "") or "").lower()
    refuse = re.search(r"\bnem\s+(kérem|kell|kérek|szeretném|szeretnék|köszönöm|érdekel|rendelek)\b", val.lower())
    # Az első kinyerés szerint nemet mondott. A szófordulatot ("nem kérem", "nem...") csak akkor nézzük, ha a
    # modell nem mondott egyértelmű igent: "Igen, de többet nem kérek" a bővítés elutasítása, nem a rendelésé.
    no_first = jel == "nem" or (jel != "igen" and bool(refuse or re.match(r"^\W*nem\b", val.lower())))
    has_v = v_dontes in ("igen", "nem", "nem egyértelmű")  # a második ellenőrzés lefutott
    no_second = v_dontes == "nem"
    if no_first or no_second:
        if (no_first and no_second) or (no_first and not has_v):
            # mindkét független döntés szerint (vagy második ellenőrzés nélkül) elutasította
            if st.lower() in ("kérte", "egyeztetni", "bizonytalan", ""):
                data["statusz"] = "Elutasítja"
            data["van_rendeles"] = False
            data["bizonytalan"] = ""
            return
        if jel != "igen":
            # a két döntés nem egyezik: nem vesszük elutasításnak (rendelés ne vesszen el), ember döntsön
            data["statusz"] = "Bizonytalan"
            data["van_rendeles"] = True
            biz = str(data.get("bizonytalan", "") or "").strip()
            why = (f"a kinyerés szerint '{jel or 'nem'}', a második ellenőrzés szerint '{v_dontes}'"
                   + (f" ({v.get('indoklas')})" if v.get("indoklas") else ""))
            data["bizonytalan"] = "; ".join(x for x in ["RENDELÉS NEM BIZTOS: " + why, biz] if x)
            return
        # jel == "igen", de a második ellenőrzés "nem": a lenti Kérte-feltételek Bizonytalanra teszik
    oka = str(data.get("egyeztetes_oka", "") or "").lower()
    rules = (cfg or {}).get("rules") or {}
    v_ar, ar = _digits(v.get("vegleges_ar")), _digits(data.get("ar"))
    ar_ok = bool(v_ar and ar and v_ar == ar and not _conflict_text(v))
    # A modell olyan ok miatt tette Egyeztetnire, ami valójában rendben van -> elbírálás Kérteként
    # (utána ugyanazok a szigorú Kérte-feltételek jönnek: idézetek, második ellenőrzés, átvétel, ár, cím).
    if st.lower() == "egyeztetni" and (
            (oka == "cím hiányos" and _address_complete(data))
            or (oka == "ár/mennyiség" and ar_ok)
            or (oka == "visszahívás/időpont" and rules.get("callback_is_kerte", False))):
        st = "Kérte"
        data["statusz"] = st
        data["megjegyzes"] = _strip_addr_notes(str(data.get("megjegyzes", "")))
        data["bizonytalan"] = _strip_addr_notes(str(data.get("bizonytalan", "")))
    if st.lower() != "kérte":
        return
    okok = []
    if jel != "igen":
        okok.append("az ügyfél válasza nem egyértelmű igen")
    if not kerdes:
        okok.append("nincs meg az operátor rendelési kérdése")
    elif transcript and not quote_in_transcript(kerdes, transcript):
        okok.append("az idézett operátor-kérdés nem található az átiratban")
    if not val:
        okok.append("nincs meg az ügyfél igen-válasza")
    elif transcript and not quote_in_transcript(val, transcript):
        okok.append("az idézett válasz nem található az átiratban")
    if v and v_dontes != "igen":
        okok.append("a második ellenőrzés szerint: " + (v.get("indoklas") or v_dontes or "nem igen"))
    if okok:
        data["statusz"] = "Bizonytalan"
        biz = str(data.get("bizonytalan", "") or "").strip()
        data["bizonytalan"] = "; ".join(x for x in ["RENDELÉS NEM BIZTOS: " + ", ".join(okok), biz] if x)
        return
    # A rendelés biztos. Kérte-hez az átvételi kérdésre adott válasz is kell (Barna szabálya).
    atv = str(v.get("atveteli_valasz", "") or "").strip()
    if v and (not atv or (transcript and not quote_in_transcript(atv, transcript))):
        data["statusz"] = "Egyeztetni"
        _add_note(data, "az átvételi kérdésre nincs válasz a felvételen")
        return
    atv_jel = str(v.get("atvetel", "") or "").strip().lower()
    if atv_jel and atv_jel != "igen":
        data["statusz"] = "Egyeztetni"
        _add_note(data, f"átvétel: {atv_jel}")
        return
    # Ár / csomag: a független ellenőrzés szerinti végső ár
    ellent = _conflict_text(v)
    zaras = str(v.get("robot_zarasa_elter", "") or "").strip()
    if not ellent and zaras and str(v.get("bovites", "")).lower() in ("egyértelmű igen", "elutasította"):
        # Az ügyfél egyértelműen döntött a bővítésről, a robot zárása tévesen mást mondott: az ügyfél szava
        # számít (felhasználói szabály, 2026-12-16), csak jelöljük.
        _add_note(data, f"DARAB: az ügyfél döntése szerint ({zaras})")
    if (v_ar and ar and v_ar != ar) or ellent:
        data["statusz"] = "Egyeztetni"
        _add_note(data, "csomag/ár ellentmondásos" + (f": {ellent}" if ellent else
                  f" (felvétel szerint {int(v_ar):,} Ft)".replace(",", " ")))
        return
    # szállítási cím nélkül nem adható fel -> egyeztetni
    if not _address_complete(data):
        data["statusz"] = "Egyeztetni"
        if "cím" not in str(data.get("megjegyzes", "")).lower():
            _add_note(data, "a rendelés megvan, a szállítási címet egyeztetni kell")
    else:
        data["megjegyzes"] = _strip_addr_notes(str(data.get("megjegyzes", "")))
        data["bizonytalan"] = _strip_addr_notes(str(data.get("bizonytalan", "")))
    if data["statusz"] == "Kérte":  # az átvételre igen volt: az "átvétel kétes" típusú megjegyzés ellentmondana
        for k in ("megjegyzes", "bizonytalan"):
            parts = [p.strip() for p in re.split(r";\s*", str(data.get(k, "") or ""))]
            data[k] = "; ".join(p for p in parts if p and not re.search(r"[aá]tv[eé]t|[aá]tveszi", p, re.I))


_CALLBACK = re.compile(r"vissza\s*h[ií]v|visszah[ií]v", re.I)


def _nev_hianyzik(data: dict, cfg: dict = None):
    """A felhasználó szabálya (2026-12-17): név nélkül nem lehet 'Kérte' egy sor. Ha a felvételen a név nem
    hangzott el (vagy nem érthető), és a levélben sincs használható név, a sor Egyeztetni státuszt kap, a
    Megjegyzés elején 'EGYEZTETNI: a vevő neve nem hangzott el'. A cím, termék és ár megmarad.
    config: rules.nev_hiany_egyeztetni: false kikapcsolja."""
    rules = (cfg or {}).get("rules") or {}
    if not rules.get("nev_hiany_egyeztetni", True) or not data.get("van_rendeles", True):
        return
    if str(data.get("statusz", "") or "").strip().lower() != "kérte":
        return
    nev = str(data.get("vevo_nev", "") or "").strip()
    if len(re.findall(r"[A-Za-zÁÉÍÓÖŐÚÜŰáéíóöőúüű]", nev)) >= 3 and not re.match(r"(?i)^(ismeretlen|nincs|n/a|-)", nev):
        return
    log.info("Egyeztetni (a vevő neve hiányzik): Kérte -> Egyeztetni")
    data["statusz"] = "Egyeztetni"
    megj = str(data.get("megjegyzes", "") or "").strip()
    data["megjegyzes"] = "; ".join(x for x in ["EGYEZTETNI: a vevő neve nem hangzott el", megj] if x)


def _mark_callback(data: dict, cfg: dict = None):
    """Ha a robot visszahívást ígért (pl. 'kolléganő visszahívja'), a sor jól látható jelölést kap: a
    Megjegyzés elejére 'VISSZAHÍVNI' kerül (config: rules.callback_label), és ha a rules.callback_status
    meg van adva (pl. 'Visszahívni'), a státusz is az lesz. Elutasított hívásnál nem jelöl."""
    if not data.get("van_rendeles", True) or str(data.get("statusz", "")).strip().lower() == "elutasítja":
        return
    rules = (cfg or {}).get("rules") or {}
    oka = str(data.get("egyeztetes_oka", "") or "").strip().lower()
    megj = str(data.get("megjegyzes", "") or "")
    if not (oka == "visszahívás/időpont" or _CALLBACK.search(megj)):
        return
    label = str(rules.get("callback_label", "VISSZAHÍVNI") or "").strip()
    if label and not megj.upper().startswith(label.upper()):
        data["megjegyzes"] = f"{label}: {megj}".strip().rstrip(":") if megj else label
    status = str(rules.get("callback_status", "") or "").strip()
    if status and str(data.get("statusz", "")).strip().lower() in ("egyeztetni", "kérte", ""):
        data["statusz"] = status


def _price_guard(data: dict, email_text: str):
    """Ha a felvétel szerinti ár eltér a VCC levél 'Értékesítési ár'-ától, a rendelést egyeztetni kell -
    kivéve, ha a független második ellenőrzés ugyanazt a végső árat hallotta (pl. elfogadott dupla csomag)."""
    if not data.get("van_rendeles", True) or str(data.get("statusz", "")).lower() != "kérte":
        return
    v = data.get("_ellenorzes") or {}
    if (_digits(v.get("vegleges_ar")) and _digits(v.get("vegleges_ar")) == _digits(data.get("ar"))
            and not _conflict_text(v)):
        return
    m = re.search(r"[ÉE]rt[eé]k[eé]s[ií]t[eé]si\s+[aá]r\s*:\s*([\d .]+)", email_text or "", re.I)
    lev = re.sub(r"\D", "", m.group(1)) if m else ""
    fel = re.sub(r"\D", "", str(data.get("ar", "")).split(",")[0])
    if lev and fel and lev != fel:
        data["statusz"] = "Egyeztetni"
        megj = str(data.get("megjegyzes", "") or "").strip()
        data["megjegyzes"] = "; ".join(x for x in [megj, "ár eltér: levélben %s Ft, felvételen %s Ft" % (f"{int(lev):,}".replace(",", " "), f"{int(fel):,}".replace(",", " "))] if x)


def _dedupe_notes(parts: list) -> str:
    seen, out = set(), []
    for p in parts:
        for x in re.split(r";\s*", p or ""):
            x = x.strip().rstrip(".")
            key = re.sub(r"\W+", " ", x.lower()).strip()
            words = frozenset(key.split())
            if not x or any(words <= s or s <= words for s in seen if s):
                continue
            seen.add(words)
            out.append(x)
    return "; ".join(out)


STD_PRICES = (4990, 5990, 6990, 7990, 8990, 9990, 11990, 12990, 14990, 15990, 17990, 19990, 24990, 29990)


def _snap_price(x: str, cands) -> str:
    """Elhallott ár igazítása a valószínű árhoz: '599' -> 5990, '9090' -> 9990 (1 számjegy eltérés)."""
    import difflib
    d = _digits(x)
    if not d:
        return d
    cands = [str(c) for c in dict.fromkeys(cands)]
    if d in cands:
        return d
    if d + "0" in cands:
        return d + "0"
    close = [c for c in cands if len(c) == len(d) and sum(a != b for a, b in zip(c, d)) == 1]
    if len(close) == 1:
        return close[0]
    close = [c for c in cands if abs(len(c) - len(d)) == 1
             and difflib.SequenceMatcher(None, c, d).ratio() >= 0.85]
    return close[0] if len(close) == 1 else d


def _fmt_ft(d: str) -> str:
    return f"{int(d):,} Ft".replace(",", " ") if d else ""


def _snap_prices(data: dict, email_text: str, subject: str = ""):
    cands = [int(x) for x in re.findall(r"\b(\d{4,5})\b", f"{subject} {email_text or ''}".replace(" ", ""))
             if 1000 <= int(x) <= 99990 and str(x).endswith("90")]
    m = re.search(r"[ÉE]rt[eé]k[eé]s[ií]t[eé]si\s+[aá]r\s*:\s*([\d .]+)", email_text or "", re.I)
    if m and _digits(m.group(1)):
        cands.insert(0, int(_digits(m.group(1))))
    cands += list(STD_PRICES)
    ar = _snap_price(data.get("ar"), cands)
    if ar and ar != _digits(data.get("ar")):
        log.info("Ár igazítva: %s -> %s", data.get("ar"), _fmt_ft(ar))
        data["ar"] = _fmt_ft(ar)
    v = data.get("_ellenorzes")
    if isinstance(v, dict) and v.get("vegleges_ar"):
        v["vegleges_ar"] = _snap_price(v["vegleges_ar"], cands)


def apply_validation(cfg, data: dict, email_text: str, subject: str = "") -> bool:
    """Irányítószám/utónév ellenőrzés; True, ha a sort ellenőrizendőként kell jelölni."""
    _snap_prices(data, email_text, subject)
    if data.get("van_rendeles", True) and (cfg.get("validation") or {}).get("enabled", True):
        # Az irányítószám/település pótlása (pl. egyetlen irányítószámú település) MÉG a státuszdöntés előtt,
        # különben a "cím nem teljes" miatt Egyeztetni lesz egy valójában teljes cím.
        try:
            from .validate import _fix_town, _load
            _load()
            if str(data.get("telepules", "") or "").strip() or str(data.get("iranyitoszam", "") or "").strip():
                _fix_town(data, [], email_text)
        except Exception as e:  # noqa: BLE001
            log.warning("Irányítószám-pótlás sikertelen: %s", e)
    _status_guard(data, cfg)
    _price_guard(data, email_text)
    if data.get("van_rendeles", True) and (cfg.get("validation") or {}).get("enabled", True):
        from .validate import validate
        notes = validate(data, email_text)
        if notes:
            biz = str(data.get("bizonytalan", "") or "").strip()
            data["bizonytalan"] = _dedupe_notes([biz] + notes)
    _nev_hianyzik(data, cfg)
    _mark_callback(data, cfg)
    try:
        from .termeknev import egysegesit
        if data.get("termek"):
            data["termek"] = egysegesit(data.get("termek"), data.get("ar"), subject, cfg)
    except Exception as e:  # noqa: BLE001
        log.warning("Termék egységesítése sikertelen: %s", e)
    if not data.get("van_rendeles", True):
        return False
    # Sárga sor csak akkor, ha a RENDELÉS maga kétes (Bizonytalan). Az Egyeztetni státusznak saját színe van
    # az A oszlopban, az adat-ellenőrzési megjegyzések (név, utca) pedig a Megjegyzés oszlopban állnak.
    status = str(data.get("statusz", "") or "").strip().lower()
    return status == "bizonytalan"


class _Default(dict):
    def __missing__(self, key):
        return ""


def build_row(cfg, pe: ParsedEmail, data: dict, link: str, transcript: str) -> list:
    cols = cfg["output"].get("columns")
    if not cols:
        row = [datetime.now().strftime("%Y-%m-%d %H:%M:%S"), pe.date, pe.subject, pe.sender]
        row += [data.get(f["key"], "") or "" for f in cfg["extraction"]["fields"]]
        row += ["igen" if data.get("van_rendeles", True) else "NEM", data.get("bizonytalan", ""), link or ""]
        if cfg["extraction"].get("include_transcript", True):
            row.append(transcript[:45000])
        row.append(pe.message_id)
        return row
    ctx = _Default(build_context(cfg, pe, data, link, transcript))
    no_order = not data.get("van_rendeles", True)
    statusz = str(ctx.get("statusz", "") or "")
    row = []
    for c in cols:
        v = c.get("value", "")
        # rendelés nélküli hívásnál (pl. Elutasítja) az eredeti táblában egy rövid megjegyzés áll itt
        if no_order and c.get("if_no_order") is not None:
            v = c["if_no_order"]
        if isinstance(v, bool):
            row.append(v)
            continue
        v = str(v).format_map(ctx).strip()
        if c.get("checkbox"):
            pat = c.get("checked_if_status")
            if pat:
                row.append(bool(re.search(pat, statusz, re.IGNORECASE)))
            else:
                row.append(v.upper() == "TRUE")
        elif c.get("number"):
            digits = re.sub(r"[^\d]", "", v.split(",")[0])
            row.append(int(digits) if digits else v)
        else:
            row.append(v)
    return row


def app_version() -> str:
    for base in (ROOT, Path(getattr(sys, "_MEIPASS", ROOT))):
        f = base / "VERSION"
        if f.exists():
            return f.read_text(encoding="utf-8").strip()
    return "ismeretlen"


def build_query(g: dict) -> str:
    q = g["query"]
    if g.get("lookback_days"):
        q += f" newer_than:{int(g['lookback_days'])}d"
    if g.get("start_date"):
        q += f" after:{g['start_date']}"
    return q


def save_review_file(cfg, pe, transcript: str, data: dict):
    """Utólagos ellenőrzéshez: tárgy + levélszöveg + átirat + kinyert adatok egy szövegfájlban (N napig)."""
    rt = cfg.get("runtime") or {}
    if not rt.get("save_review_files", True):
        return
    try:
        import json
        d = Path(rt.get("review_dir", "data/ellenorzes"))
        if not d.is_absolute():
            d = ROOT / d
        d.mkdir(parents=True, exist_ok=True)
        safe = re.sub(r"[^\w.-]", "_", pe.message_id)[:60]
        f = d / f"{datetime.now():%Y%m%d_%H%M%S}_{safe}.txt"
        f.write_text(f"TÁRGY: {pe.subject}\n\n=== LEVÉL ===\n{pe.text[:4000]}\n\n=== ÁTIRAT ===\n{transcript}"
                     f"\n\n=== KINYERT ADATOK ===\n{json.dumps(data, ensure_ascii=False, indent=1)}\n",
                     encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        log.warning("Ellenőrző fájl mentése sikertelen: %s", e)


def cleanup_old_files(cfg):
    """A megőrzött hangfájlok és ellenőrző fájlok törlése runtime.keep_days nap után."""
    rt = cfg.get("runtime") or {}
    days = float(rt.get("keep_days", 7))
    limit = time.time() - days * 86400
    try:
        STATS.cleanup(days)
    except Exception as e:  # noqa: BLE001
        log.warning("Statisztika takarítás hiba: %s", e)
    dirs = [rt.get("review_dir", "data/ellenorzes"), (cfg.get("audio") or {}).get("download_dir", "data/audio")]
    for dd in dirs:
        d = Path(dd)
        if not d.is_absolute():
            d = ROOT / d
        if not d.is_dir():
            continue
        for f in d.iterdir():
            try:
                if f.is_file() and f.stat().st_mtime < limit:
                    f.unlink()
            except OSError:
                pass


def _parse_reset(v):
    """resets_at (ISO szöveg vagy epoch) -> epoch másodperc, vagy None."""
    if v in (None, ""):
        return None
    try:
        f = float(v)
        return f / 1000 if f > 1e11 else f
    except (TypeError, ValueError):
        pass
    try:
        from datetime import datetime
        return datetime.fromisoformat(str(v).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def claude_limit_pause(cfg, now=None):
    """(szünet_eddig_epoch, ok). Szünet, ha a Claude 5 órás kerete elérte a
    runtime.claude_pause_at_pct százalékot (alap 90; 0 = kikapcsolva), vagy bármely keret 100%-on
    van (ne menjen át extra használatba). A kezelőfelület usage_limits gyorsítótárát olvassa;
    ha az nincs vagy nem ad adatot, nincs automatikus szünet."""
    pct = float((cfg.get("runtime") or {}).get("claude_pause_at_pct", 90) or 0)
    if pct <= 0:
        return 0.0, ""
    try:
        from . import usage_limits
        d = usage_limits.get_cached() or {}
    except Exception:  # noqa: BLE001
        return 0.0, ""
    now = now or time.time()
    best = (0.0, "")
    for w in d.get("windows") or []:
        u = w.get("utilization")
        if u is None:
            continue
        limit = pct if w.get("key") == "five_hour" else 100.0
        if float(u) >= limit:
            until = (_parse_reset(w.get("resets_at")) or now + 15 * 60) + 60
            if until > best[0]:
                best = (until, f"{w.get('label') or w.get('key')}: {float(u):.0f}% (határ {limit:.0f}%)")
    return best


def _user_paused():
    """A kezelőfelület Szünet gombja (STATS.paused); a felület nélkül mindig False."""
    try:
        from .stats import STATS
    except Exception:  # noqa: BLE001
        return False
    return bool(getattr(STATS, "paused", False))


def _set_stats(**kw):
    try:
        from .stats import STATS
    except Exception:  # noqa: BLE001
        return
    for k, v in kw.items():
        setattr(STATS, k, v)


class Pipeline:
    def __init__(self, cfg, gmail, transcriber, extractor, sink, state):
        import threading
        self.cfg, self.gmail, self.tr, self.ex, self.sink, self.state = (
            cfg, gmail, transcriber, extractor, sink, state)
        # Párhuzamos feldolgozás (runtime.workers): a GPU-s átírás egyszerre csak egy, a Claude-hívások
        # párhuzamosan futnak. A Gmail- és a táblázat-kliens nem szálbiztos, ezért zárral.
        self._tr_lock = threading.Lock()
        self._gmail_lock = threading.Lock()
        self._sink_lock = threading.Lock()
        self._limit_until = 0.0  # Claude-keret miatti automatikus szünet vége
        self._claude_down_until = 0.0  # ha a Claude nem érhető el (belépés/keret), addig nem dolgozunk fel
        self._pe_cache = {}  # message id -> ParsedEmail (a nagy sor miatt ne töltsük le körönként újra)

    def process(self, pe: ParsedEmail):
        """Egy levél feldolgozása. Visszaadja: (kinyert adatok, ellenőrizendő-e, átirat)."""
        acfg = self.cfg["audio"]
        link = pick_audio_link(pe.links, acfg.get("link_patterns", []))
        STATS.step("letoltes")
        STATS.set(hang_url=link or "")
        if link:
            direct = unwrap_tracking_link(link) if acfg.get("unwrap_tracking_links", True) else link
            log.info("Hanglink: %s", direct)
            path = audio.download_link(direct, pe.message_id, acfg["download_dir"],
                                       acfg.get("download_timeout_seconds", 120), acfg.get("extra_headers"))
        elif acfg.get("use_attachments", True) and pe.audio_attachments:
            att = pe.audio_attachments[0]
            log.info("Hang csatolmány: %s", att.filename)
            with self._gmail_lock:
                blob = self.gmail.get_attachment(pe.message_id, att.attachment_id)
            path = audio.save_bytes(blob, pe.message_id, att.filename, acfg["download_dir"])
        else:
            raise RuntimeError(f"Nem találtam hangfájlt a levélben. Linkek: {pe.links[:10]}")
        STATS.set(audio_file=str(path))
        try:
            STATS.note("vár a videókártyára")
            with self._tr_lock:  # a GPU-s átírás egyszerre csak egy
                STATS.step("atiras")
                self.tr.on_progress = STATS.progress
                transcript = self.tr.transcribe(path, hint=pe.subject, email_text=pe.text)
                STATS.device = getattr(self.tr, "_device", "") or STATS.device
                STATS.set(audio_seconds=getattr(self.tr, "last_duration", None), device=STATS.device)
            if not transcript.strip():
                raise RuntimeError("Üres átirat (néma vagy hibás hangfájl?)")
            # A kinyerés és a független második ellenőrzés egymástól független: párhuzamosan futnak.
            STATS.step("kinyeres")
            from concurrent.futures import ThreadPoolExecutor
            with ThreadPoolExecutor(max_workers=2) as px:
                f_data = px.submit(STATS.bind(self.ex.extract), transcript, pe.text, pe.subject)
                f_chk = px.submit(STATS.bind(_second_check_result), self.cfg, self.ex, transcript)
                data = f_data.result()
                STATS.step("ellenorzes")
                chk = f_chk.result()
            if chk is not None:
                data["_ellenorzes"] = chk
            data = escalate_decision(self.cfg, self.ex, transcript, pe, data)
            run_refine(self.cfg, self.ex, transcript, pe.text, data)
            data["_atirat"] = transcript
            flag = apply_validation(self.cfg, data, pe.text, pe.subject)
            data.pop("_atirat", None)
            STATS.step("iras")
            row = build_row(self.cfg, pe, data, link, transcript)
            with self._sink_lock:
                self.sink.append(row, highlight=flag)
                written = getattr(self.sink, "last_written", None)
            _remember_row(self.cfg, row)
            if written:
                import json
                STATS.set(sheet_baseline=json.dumps({k: (v if isinstance(v, (bool, int, float)) else str(v))
                                                     for k, v in written.items() if k},
                                                    ensure_ascii=False))
            log.info("Rögzítve: %s | %s", data.get("vevo_nev", "?"), pe.subject)
            save_review_file(self.cfg, pe, transcript, data)
            return data, flag, transcript
        finally:
            if not acfg.get("keep_audio_files", False):
                Path(path).unlink(missing_ok=True)

    def _handle(self, mid: str, pe: ParsedEmail):
        from .extract import ClaudeUnavailable
        g = self.cfg["gmail"]
        max_att = self.cfg["runtime"].get("max_attempts", 3)
        if time.time() < self._claude_down_until:
            return
        STATS.call_start(mid, pe.subject, _email_name(pe.text))
        try:
            data, flag, transcript = self.process(pe)
            STATS.call_end(True, data, flagged=flag, transcript=transcript)
            self.state.mark_ok(mid, pe.subject)
            with self._gmail_lock:
                self.gmail.add_label(mid, g.get("processed_label"))
        except ClaudeUnavailable as e:
            # Nem a levél hibája: nem számít próbálkozásnak, a levél megvárja, míg a Claude újra elérhető.
            wait = float(self.cfg["runtime"].get("claude_retry_minutes", 5))
            if time.time() >= self._claude_down_until:
                log.error("A Claude nem érhető el (%s) - %g perc múlva próbálom újra. Belépés: "
                          "RendelesAgent.exe --claude-belepes", e, wait)
            self._claude_down_until = time.time() + wait * 60
            STATS.call_abort()
            STATS.claude_down_until = self._claude_down_until
        except Exception as e:
            log.exception("Hiba a levél feldolgozásakor (%s, %s): %s", mid, pe.subject, e)
            STATS.call_end(False, error=e)
            self.state.mark_error(mid, pe.subject, e)
            if self.state.attempts(mid) >= max_att:
                log.error("Feladva %d próba után: %s", max_att, pe.subject)
                with self._gmail_lock:
                    self.gmail.add_label(mid, g.get("error_label"))

    def run_once(self):
        from concurrent.futures import ThreadPoolExecutor
        g = self.cfg["gmail"]
        max_att = self.cfg["runtime"].get("max_attempts", 3)
        subj_rx = re.compile(g["subject_regex"], re.I) if g.get("subject_regex") else None
        prio_rx = re.compile(g["priority_regex"], re.I) if g.get("priority_regex") else None
        cleanup_old_files(self.cfg)
        if time.time() < self._claude_down_until:
            return 0
        until, why = claude_limit_pause(self.cfg)
        if until > time.time():
            if self._limit_until <= time.time():
                log.warning("Claude-keret: %s - szünet %s-ig, utána magától folytatja",
                            why, time.strftime("%H:%M", time.localtime(until)))
            self._limit_until = until
            _set_stats(limit_paused=why, limit_paused_until=until)
            return 0
        if self._limit_until:
            log.info("Claude-keret rendben, folytatom a feldolgozást")
            self._limit_until = 0.0
            _set_stats(limit_paused="", limit_paused_until=0.0)
        ids = self.gmail.search(build_query(g))
        new = [i for i in ids if self.state.should_process(i, max_att)]
        STATS.matches = len(ids)
        STATS.set_queue(list(reversed(new)))  # a levelek adatai lent, a beolvasás után kerülnek mellé
        if new:
            log.info("%d találat, ebből %d feldolgozandó", len(ids), len(new))
        # A nemrég hibázott leveleket (pl. üres/még el nem készült felvétel) csak pár perc múlva próbáljuk újra
        wait_min = float(self.cfg["runtime"].get("retry_after_minutes", 10))
        new = [i for i in new if not self.state.recent_error(i, wait_min)]
        order = list(reversed(new))  # legrégebbi először
        if g.get("priority_query") and new:  # pl. ÁDÁM HANGGAL előre: külön keresés, letöltés nélkül
            try:
                prio = set(self.gmail.search(f"{build_query(g)} {g['priority_query']}"))
                order.sort(key=lambda m: 0 if m in prio else 1)  # stabil: azon belül időrend
            except Exception as e:  # noqa: BLE001
                log.warning("Elsőbbségi keresés sikertelen: %s", e)
        workers = max(1, int(self.cfg["runtime"].get("workers", 3)))
        batch = max(workers, int(self.cfg["runtime"].get("batch_size", workers * 4)))
        # Csak a következő adagot töltjük le (a Gmail percenkénti korlátja miatt nem az egész sort)
        todo, fetched = [], 0
        for mid in order:
            if _stop or _user_paused() or len(todo) >= batch or fetched >= batch * 4:
                break
            fetched += 1
            pe = self._pe_cache.get(mid)
            if pe is None:
                with self._gmail_lock:
                    pe = parse_gmail_message(self.gmail.get(mid))
                self._pe_cache[mid] = pe
            if subj_rx and not subj_rx.search(pe.subject):
                self.state.mark_ok(mid, pe.subject)  # nem ránk tartozik, többet ne nézze
                STATS.queue_skip(mid, pe.subject, "nem ránk tartozik (tárgy)")
                self._pe_cache.pop(mid, None)
                continue
            todo.append((mid, pe))
        if prio_rx:  # tartalék: a tárgy alapján is előre
            todo.sort(key=lambda t: 0 if prio_rx.search(t[1].subject) else 1)
        rest = max(0, len(order) - fetched)
        # A felület „Sorban vár” listája: előbb ez az adag (letöltött adatokkal), utána a többi (csak azonosító,
        # vagy ha korábban már láttuk, a tárgya) – itt nincs külön Gmail-lekérés.
        metas = {m: {"subject": p.subject, "sender": p.sender, "date": _iso_date(p.date)} for m, p in todo}
        STATS.set_queue([m for m, _ in todo] + order[fetched:], metas.get, self.state.attempts)

        def job(item):
            mid, pe = item
            if _stop or _user_paused():  # Szünet után új hívásba már nem kezd bele
                return
            with self._sink_lock:
                done = hasattr(self.sink, "contains") and self.sink.contains(mid)
            if done:
                log.info("Már szerepel a táblázatban, kihagyom: %s", pe.subject)
                self.state.mark_ok(mid, pe.subject)
                STATS.queue_skip(mid, pe.subject, "már szerepel a táblázatban")
                return
            STATS.queue_pop(mid)
            self._handle(mid, pe)

        for mid, _ in todo:
            self._pe_cache.pop(mid, None)
        if workers == 1:
            for item in todo:
                job(item)
        else:
            with ThreadPoolExecutor(max_workers=workers) as px:
                list(px.map(job, todo))
        return rest


def _remember_row(cfg, row):
    """A táblázatba írt sort helyben is megjegyzi a kezelőfelület Rendelések nézetéhez (nincs plusz MI-hívás)."""
    try:
        import json
        rec = {h: (v if isinstance(v, (bool, int, float)) else str(v)) for h, v in zip(headers_for(cfg), row)}
        tel = next((str(v) for h, v in rec.items() if "telefon" in h.lower()), "")
        STATS.set(row_json=json.dumps(rec, ensure_ascii=False), telefon=tel)
    except Exception as e:  # noqa: BLE001
        log.debug("Sor mentése a felülethez sikertelen: %s", e)


_instance_sock = None


def _single_instance(port: int = 8767) -> bool:
    """Egyszerre csak egy feldolgozó fusson (különben ugyanazt a levelet kétszer írná be)."""
    global _instance_sock
    import socket
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        s.bind(("127.0.0.1", port))
        s.listen(1)
    except OSError:
        s.close()
        return False
    _instance_sock = s
    return True


def _iso_date(d: str) -> str:
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(d).astimezone().replace(tzinfo=None).isoformat(timespec="seconds")
    except Exception:  # noqa: BLE001
        return d or ""


def _email_name(text: str) -> str:
    m = re.search(r"N[eé]v\s*:\s*(.+)", text or "")
    return m.group(1).strip()[:80] if m else ""


def _handle_stop(*_):
    global _stop
    _stop = True
    log.info("Leállítás kérése, a folyamatban lévő levél után kilépek...")


def run_test(cfg, real_claude: bool):
    """Teszt mód: nincs Gmail, nincs hangfájl, kamu átirat -> kinyerés -> CSV."""
    from .extract import Extractor, FakeExtractor
    transcript = (ROOT / "tests" / "minta_atirat.txt").read_text(encoding="utf-8")
    email_html = (ROOT / "tests" / "minta_email.html").read_text(encoding="utf-8")
    from .email_parse import extract_links, html_to_text
    pe = ParsedEmail(message_id="TESZT-" + datetime.now().strftime("%H%M%S"),
                     subject=(ROOT / "tests" / "minta_targy.txt").read_text(encoding="utf-8").strip(),
                     sender="teszt@pelda.hu",
                     date=datetime.now().isoformat(timespec="seconds"),
                     html=email_html, text=html_to_text(email_html),
                     links=extract_links("", email_html))
    link = pick_audio_link(pe.links, cfg["audio"]["link_patterns"])
    log.info("Talált linkek: %s", pe.links)
    log.info("Kiválasztott hanglink: %s", link)
    if link:
        log.info("Kibontott (közvetlen) hanglink: %s", unwrap_tracking_link(link))
    if real_claude:
        if not os.environ.get("ANTHROPIC_API_KEY"):
            sys.exit("Nincs ANTHROPIC_API_KEY környezeti változó.")
        ex = Extractor(cfg["extraction"])
    else:
        ex = FakeExtractor(cfg["extraction"])
    data = ex.extract(transcript, pe.text, pe.subject)
    log.info("Kinyert adatok: %s", data)
    out_cfg = dict(cfg["output"]) if os.environ.get("TESZT_ELES_KIMENET") else {"type": "csv", "csv": cfg["output"]["csv"]}
    sink = make_sink(out_cfg, headers_for(cfg))
    flag = apply_validation(cfg, data, pe.text)
    sink.append(build_row(cfg, pe, data, link, transcript), highlight=flag)
    log.info("Teszt sor kiírva (%s)", out_cfg["type"])


def load_api_key():
    """Claude API kulcs: környezeti változóból, vagy a secrets/anthropic_api_key.txt fájlból."""
    if not os.environ.get("ANTHROPIC_API_KEY"):
        f = ROOT / "secrets" / "anthropic_api_key.txt"
        if f.exists():
            os.environ["ANTHROPIC_API_KEY"] = f.read_text(encoding="utf-8").strip()


def build_pipeline(cfg):
    from .extract import make_extractor
    from .gmail_client import GmailClient
    from .transcribe import Transcriber
    state = StateStore(cfg["runtime"]["state_db"])
    gmail = GmailClient(cfg["gmail"]["credentials_file"], cfg["gmail"]["token_file"])
    return Pipeline(cfg, gmail, Transcriber(cfg["transcription"]), make_extractor(cfg["extraction"]),
                    make_sink(cfg["output"], headers_for(cfg)), state)


def run_check(cfg):
    """Beállítás-ellenőrzés: végigpróbál minden kapcsolatot, és érthetően kiírja az eredményt."""
    results = []

    def step(name, fn):
        print(f"\n--- {name} ...", flush=True)
        try:
            msg = fn()
            results.append((name, True, msg or ""))
            print(f"    RENDBEN {msg or ''}")
        except Exception as e:
            err = str(e)
            if "authentication" in err.lower() or "api_key" in err.lower():
                err = "Nincs Claude API kulcs: tedd a kulcsot a secrets\\anthropic_api_key.txt fájlba"
            elif "huggingface" in err.lower() or "403" in err:
                err += " (a beszédfelismerő modell letöltése nem sikerült: van internet?)"
            results.append((name, False, err))
            e = err
            print(f"    HIBA: {e}")
            log.exception("Ellenőrzés hiba: %s", name)

    def gmail():
        from .gmail_client import GmailClient
        g = GmailClient(cfg["gmail"]["credentials_file"], cfg["gmail"]["token_file"])
        return f"({len(g.search(build_query(cfg['gmail'])))} illeszkedő levél)"

    def sheet():
        make_sink(cfg["output"], headers_for(cfg))
        return f"({cfg['output']['type']})"

    def claude():
        from .extract import make_extractor
        d = make_extractor(cfg["extraction"]).extract("Szabó Péter vagyok, a 2100 Gödöllő, Fő utca 1. alá kérek két dobozt.")
        return f"(próba név: {d.get('vevo_nev')})"

    def whisper():
        from .transcribe import Transcriber
        t = Transcriber(cfg["transcription"])
        if t.provider == "local":
            t._local_model()
        return "(első alkalommal a modell letöltése több percig tarthat)"

    step("1. Gmail kapcsolat (első alkalommal böngészőben jóvá kell hagyni)", gmail)
    step("2. Táblázat kapcsolat", sheet)
    step("3. Claude API", claude)
    step("4. Beszédfelismerő modell", whisper)
    print("\n========== ÖSSZEGZÉS ==========")
    for name, ok, msg in results:
        print(f"{'OK  ' if ok else 'HIBA'}  {name}  {'' if ok else msg}")
    return all(ok for _, ok, _ in results)


def run_ui(cfg):
    """Kezelőfelület megnyitása. Ha az agent fut, csak a böngészőt nyitja meg; ha nem, maga szolgálja ki
    az adatokat (megtekintés), amíg ez az ablak nyitva van."""
    import webbrowser
    from . import dashboard
    port = int((cfg.get("dashboard") or {}).get("port", dashboard.DEFAULT_PORT))
    url = f"http://localhost:{port}"
    # az agent épp indulhat (pl. telepítés után): pár másodpercig várunk rá
    for _ in range(8):
        if dashboard.is_running(port):
            webbrowser.open(url)
            return
        time.sleep(1)
    logging.basicConfig(level=logging.WARNING)
    STATS.mode = "csak_felulet"
    STATS.version = app_version()
    STATS.open(cfg["runtime"]["state_db"], cfg)
    if not dashboard.start(port, ROOT):
        sys.exit(f"A kezelőfelület nem indult el (a {port}-es port foglalt).")
    webbrowser.open(url)
    print("Az agent most NEM fut, a kezelőfelület csak a korábbi adatokat mutatja.")
    print(f"Kezelőfelület: {url}  - ha bezárod ezt az ablakot, a felület is leáll.")
    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=str(ROOT / "config.yaml"))
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--test", action="store_true")
    ap.add_argument("--real-claude", action="store_true")
    ap.add_argument("--check", action="store_true", help="beállítások ellenőrzése")
    ap.add_argument("--ui", action="store_true", help="kezelőfelület megnyitása a böngészőben")
    ap.add_argument("--nevteszt", action="store_true", help="név/cím javító MI kipróbálása kitalált eseteken")
    ap.add_argument("--claude-belepes", action="store_true", help="Claude bejelentkezés ellenőrzése / indítása")
    ap.add_argument("--atiras", metavar="HANGFAJL", help="egy hangfájl átírása a mostani beállításokkal (kiírja)")
    ap.add_argument("--atiras-id", metavar="LEVELAZONOSITO",
                    help="egy már feldolgozott hívás újra-átírása az élessel azonos módon (tárgy és név a "
                         "levélből, a data\\state.sqlite alapján); csak kiírja, semmit nem módosít")
    args = ap.parse_args()

    os.chdir(ROOT)  # relatív útvonalak a program mappájához képest
    cfg = load_config(args.config)
    if args.ui:
        return run_ui(cfg)
    setup_logging(cfg["runtime"]["log_dir"])
    load_api_key()
    if args.test:
        return run_test(cfg, args.real_claude)
    if args.claude_belepes:
        from .claude_auth import cli_login_check
        rc = cli_login_check()
        if getattr(sys, "frozen", False) and sys.stdin and sys.stdin.isatty():
            input("\nNyomj Entert a bezáráshoz...")
        sys.exit(rc)
    if args.atiras or args.atiras_id:
        from .transcribe import Transcriber
        # a részletek (pl. az újrahallgatás) a hibakimenetre mennek, az átirat a szabványos kimenetre (UTF-8)
        for st in (sys.stdout, sys.stderr):
            try:
                st.reconfigure(encoding="utf-8")
            except Exception:  # noqa: BLE001
                pass
        logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stderr)
        path, hint, email_text = args.atiras, "", ""
        if args.atiras_id:
            import sqlite3
            db = Path((cfg.get("runtime") or {}).get("state_db", "data/state.sqlite"))
            db = db if db.is_absolute() else ROOT / db
            con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            row = con.execute("select audio_file, subject, email_name from calls where message_id=?",
                              (args.atiras_id,)).fetchone()
            if not row:
                sys.exit(f"Nincs ilyen hívás az adatbázisban: {args.atiras_id}")
            audio_file, hint, name = row
            path = path or str(audio_file if Path(audio_file).is_absolute() else ROOT / audio_file)
            email_text = f"Név: {name}" if name else ""
        print(Transcriber(cfg["transcription"]).transcribe(path, hint=hint or "", email_text=email_text))
        return
    if args.nevteszt:
        from .extract import make_extractor
        from .refine import selftest
        return selftest(make_extractor(cfg["extraction"]))
    if args.check:
        ok = run_check(cfg)
        if getattr(sys, "frozen", False) and sys.stdin and sys.stdin.isatty():
            input("\nNyomj Entert a bezáráshoz...")
        sys.exit(0 if ok else 1)

    if not _single_instance():
        log.error("A Rendelésrögzítő már fut ezen a gépen (háttérben vagy egy másik ablakban); ez a példány kilép.")
        return
    signal.signal(signal.SIGINT, _handle_stop)
    signal.signal(signal.SIGTERM, _handle_stop)
    STATS.version = app_version()
    STATS.open(cfg["runtime"]["state_db"], cfg)
    if STATS.paused:
        log.info("Szüneteltetve indul (a Szünet gomb a legutóbbi futáskor be volt kapcsolva); Folytatás a kezelőfelületen.")
    dcfg = cfg.get("dashboard") or {}
    if dcfg.get("enabled", True):
        from . import dashboard, remote
        remote.configure(cfg, ROOT)
        dashboard.start(int(dcfg.get("port", dashboard.DEFAULT_PORT)), ROOT, retry=True)
    # Induláskor (pl. gépindításkor) még nem biztos, hogy van internet: újrapróbálja.
    wait = 30
    while True:
        try:
            pipe = build_pipeline(cfg)
            break
        except FileNotFoundError:
            raise
        except Exception as e:
            log.exception("Indulási hiba, %d mp múlva újra: %s", wait, e)
            time.sleep(wait)
            wait = min(wait * 2, 900)
    log.info("Agent elindult (verzió: %s). Keresés: %s", app_version(), build_query(cfg["gmail"]))
    interval = cfg["gmail"].get("poll_interval_seconds", 60)
    backoff = interval
    while not _stop:
        rest = 0
        if not STATS.paused:
            STATS.last_poll = time.time()
            try:
                rest = pipe.run_once() or 0
                backoff = interval
                STATS.last_poll_ok, STATS.last_poll_error = True, ""
            except Exception as e:  # pl. nincs internet: vár és újrapróbál, nem áll le
                log.exception("Hiba a körben, %d mp múlva újra: %s", backoff, e)
                backoff = min(backoff * 2, 1800)
                STATS.last_poll_ok, STATS.last_poll_error = False, str(e)[:300]
            try:  # a táblázatban kézzel javított adatok figyelése (tanulás), Claude nélkül
                from . import sheet_learn
                sheet_learn.auto(ROOT, STATS, cfg)
            except Exception as e:  # noqa: BLE001
                log.debug("Táblázat-javítások: %s", e)
            try:  # napi kiértékelés csendes órában (egy Claude-hívás/nap; magas keretnél kihagyja)
                from . import evaluation
                evaluation.auto_daily(STATS, ROOT, cfg)
            except Exception as e:  # noqa: BLE001
                log.debug("Kiértékelés: %s", e)
            if rest and not args.once and not _stop and not STATS.paused:
                log.info("Még %d levél vár, folytatom", rest)  # nincs szünet a körök között
                continue
        if args.once:
            break
        STATS.next_poll = time.time() + backoff
        STATS.poll_now.clear()
        end = time.time() + backoff
        while not _stop and time.time() < end:
            if STATS.poll_now.wait(1):  # "Ellenőrzés most" / "Folytatás" gomb
                break
        STATS.next_poll = None
    log.info("Agent leállt.")


if __name__ == "__main__":
    main()

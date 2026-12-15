"""Kiértékelés: a hívások összesítése napi / heti / havi bontásban a script fejlesztéséhez.

A számok (konverzió, kifogások, kérdések, tölcsér, kiegészítő ajánlat, megmenthető ügyfelek) helyben,
tokenek nélkül készülnek a hívásonkénti 'kiertekeles' címkékből (a kinyerés írja a data_json-ba).
A szöveges javaslatot időszakonként EGY Claude-hívás írja (report()), az eredmény a
data/kiertekeles mappába kerül, így újra megnyitva nem kerül tokenbe.
"""
from __future__ import annotations

import json
import logging
import re
import threading
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

log = logging.getLogger(__name__)

KIFOGAS_TIPUSOK = ["drága", "nincs rá szükség", "már van / máshol vette", "gondolkodnia kell", "nem bízik",
                   "egészségügyi aggály", "szállítás / átvétel", "családtaggal egyeztet", "nem érti / rossz hallás",
                   "egyéb"]
SZAKASZOK = ["bemutatás", "ár", "szállítás / átvétel", "adatfelvétel", "kiegészítő ajánlat"]
NAPSZAKOK = [(0, 9, "9 előtt"), (9, 12, "9–12"), (12, 15, "12–15"), (15, 18, "15–18"), (18, 24, "18 után")]
HOSSZAK = [(0, 60, "1 perc alatt"), (60, 120, "1–2 perc"), (120, 240, "2–4 perc"), (240, 420, "4–7 perc"),
           (420, 10 ** 9, "7 perc felett")]
_lock = threading.Lock()
_running = {}


# ---------- időszakok ----------
def period_range(kind: str, key: str = ""):
    """kind: nap | het | honap. key: 2026-12-15 | 2026-W51 | 2026-12 (üres = az aktuális).
    Visszaad: (key, kezdet ISO, vég ISO (kizárólagos), címke)."""
    today = date.today()
    if kind == "het":
        if key:
            y, w = key.split("-W")
            start = date.fromisocalendar(int(y), int(w), 1)
        else:
            start = today - timedelta(days=today.weekday())
        end = start + timedelta(days=7)
        iy, iw, _ = start.isocalendar()
        key = f"{iy}-W{iw:02d}"
        label = f"{start:%Y.%m.%d.} – {end - timedelta(days=1):%m.%d.}"
    elif kind == "honap":
        start = date(int(key[:4]), int(key[5:7]), 1) if key else today.replace(day=1)
        end = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
        key = f"{start:%Y-%m}"
        label = f"{start:%Y.%m.}"
    else:
        kind = "nap"
        start = date.fromisoformat(key) if key else today
        end = start + timedelta(days=1)
        key = start.isoformat()
        label = f"{start:%Y.%m.%d.}"
    return key, start.isoformat() + "T00:00:00", end.isoformat() + "T00:00:00", label


def shift(kind: str, key: str, step: int) -> str:
    k, s, _, _ = period_range(kind, key)
    d = date.fromisoformat(s[:10])
    if kind == "het":
        d += timedelta(days=7 * step)
    elif kind == "honap":
        m = d.month - 1 + step
        d = date(d.year + m // 12, m % 12 + 1, 1)
    else:
        d += timedelta(days=step)
    return period_range(kind, d.isoformat() if kind == "nap" else
                        (f"{d.isocalendar()[0]}-W{d.isocalendar()[1]:02d}" if kind == "het" else f"{d:%Y-%m}"))[0]


# ---------- segédek ----------
def lista_of(subject: str) -> str:
    s = (subject or "").upper()
    if "ÁDÁM" in s:
        return "ÁDÁM HANGGAL"
    if "FEJLESZTETT" in s:
        return "FEJLESZTETT NAGYLISTA"
    if "NAGYLISTA" in s:
        return "ÚJ NAGYLISTA"
    return "egyéb"


def _bin(v, bins):
    for lo, hi, name in bins:
        if lo <= v < hi:
            return name
    return bins[-1][2]


def _norm(t: str) -> str:
    t = re.sub(r"[^\wáéíóöőúüű ]+", " ", (t or "").lower())
    return " ".join(t.split())[:80]


def _pct(a, b):
    return round(100.0 * a / b, 1) if b else None


def _ido(t):
    m = re.search(r"(\d{1,2}):(\d{2})", str(t or ""))
    return f"{int(m.group(1))}:{m.group(2)}" if m else ""


class _Group:
    def __init__(self):
        self.n = 0
        self.kerte = 0

    def add(self, ok):
        self.n += 1
        self.kerte += 1 if ok else 0

    def out(self, name):
        return {"nev": name, "hivas": self.n, "rendeles": self.kerte, "konverzio": _pct(self.kerte, self.n)}


def _groups(d: dict, order=None, min_n=1):
    items = [g.out(k) for k, g in d.items() if g.n >= min_n]
    if order:
        items.sort(key=lambda x: order.index(x["nev"]) if x["nev"] in order else 99)
    else:
        items.sort(key=lambda x: -x["hivas"])
    return items


# ---------- összesítés (tokenek nélkül) ----------
def _rows(stats, start, end):
    return stats._q("""SELECT message_id, subject, started_at, statusz, vevo_nev, telefon, termek, ar, audio_seconds,
                              data_json, transcript IS NOT NULL AS van_atirat, hang_url
                       FROM calls WHERE result='ok' AND started_at >= ? AND started_at < ?
                       ORDER BY started_at""", (start, end))


def aggregate(stats, root: Path, kind: str = "nap", key: str = "") -> dict:
    key, start, end, label = period_range(kind, key)
    rows = _rows(stats, start, end)
    tot = _Group()
    by_termek, by_ar, by_lista, by_napszak, by_hossz = (defaultdict(_Group) for _ in range(5))
    by_nap = defaultdict(_Group)
    statuszok = Counter()
    hangulat = Counter()
    kif = defaultdict(lambda: {"n": 0, "kezelve": 0, "rendelt": 0, "rendelt_kezelve": 0, "peldak": []})
    kerd = defaultdict(lambda: {"n": 0, "megvalaszolva": 0, "kerdes": "", "peldak": []})
    kieses = Counter()
    upsell = defaultdict(_Group)
    dontes_okok = Counter()
    megmentheto, legjobb, leggyengebb = [], [], []
    kiertekelt = 0
    hossz_kerte, hossz_nem = [], []
    for r in rows:
        try:
            d = json.loads(r["data_json"] or "{}")
        except Exception:  # noqa: BLE001
            d = {}
        st = r["statusz"] or ""
        ok = st == "Kérte"
        statuszok[st or "—"] += 1
        tot.add(ok)
        sec = float(r["audio_seconds"] or 0)
        by_termek[(r["termek"] or "—").strip() or "—"].add(ok)
        ar = stats.price_num(r["ar"])
        by_ar[f"{ar:,} Ft".replace(",", " ") if ar else "—"].add(ok)
        by_lista[lista_of(r["subject"])].add(ok)
        try:
            by_napszak[_bin(int(r["started_at"][11:13]), NAPSZAKOK)].add(ok)
        except Exception:  # noqa: BLE001
            pass
        if sec:
            by_hossz[_bin(sec, HOSSZAK)].add(ok)
            (hossz_kerte if ok else hossz_nem).append(sec)
        by_nap[r["started_at"][:10]].add(ok)
        base = {"id": r["message_id"], "nev": r["vevo_nev"] or "", "telefon": r["telefon"] or "",
                "statusz": st, "datum": r["started_at"], "termek": r["termek"] or "", "hossz": sec}
        k = d.get("kiertekeles") if isinstance(d.get("kiertekeles"), dict) else None
        if not k:
            if st in ("Egyeztetni", "Bizonytalan"):
                megmentheto.append(dict(base, ok=d.get("bizonytalan") or d.get("megjegyzes") or st))
            continue
        kiertekelt += 1
        hangulat[k.get("hangulat") or "—"] += 1
        kifs = [x for x in (k.get("kifogasok") or []) if isinstance(x, dict)]
        for x in kifs:
            t = x.get("tipus") if x.get("tipus") in KIFOGAS_TIPUSOK else "egyéb"
            e = kif[t]
            e["n"] += 1
            e["kezelve"] += 1 if x.get("kezelve") else 0
            e["rendelt"] += 1 if ok else 0
            e["rendelt_kezelve"] += 1 if ok and x.get("kezelve") else 0
            if len(e["peldak"]) < 8:
                e["peldak"].append(dict(base, idezet=(x.get("idezet") or "")[:200], idopont=_ido(x.get("idopont")),
                                        kezelve=bool(x.get("kezelve"))))
        for q in (k.get("kerdesek") or []):
            if not isinstance(q, dict) or not q.get("kerdes"):
                continue
            e = kerd[_norm(q["kerdes"])]
            e["n"] += 1
            e["kerdes"] = e["kerdes"] or q["kerdes"][:200]
            e["megvalaszolva"] += 1 if q.get("megvalaszolva") else 0
            if len(e["peldak"]) < 5:
                e["peldak"].append(dict(base, idopont=_ido(q.get("idopont")), megvalaszolva=bool(q.get("megvalaszolva"))))
        sz = k.get("kieses_szakasz") or "nem esett ki"
        if not ok:
            kieses[sz] += 1
        u = k.get("kiegeszito_ajanlat") or "nem volt"
        upsell[u].add(ok)
        if k.get("dontes_oka"):
            dontes_okok[(("+ " if ok else "− ") + k["dontes_oka"].strip())[:90]] += 1
        first_kif = next((x for x in kifs), None)
        if st in ("Egyeztetni", "Bizonytalan") or (
                st == "Elutasítja" and any(x.get("tipus") in ("gondolkodnia kell", "családtaggal egyeztet")
                                           for x in kifs)):
            megmentheto.append(dict(base, ok=(first_kif or {}).get("idezet") or k.get("dontes_oka") or st,
                                    idopont=_ido((first_kif or {}).get("idopont"))))
        if ok and any(x.get("kezelve") for x in kifs):
            x = next(x for x in kifs if x.get("kezelve"))
            legjobb.append(dict(base, ok="Kifogás után mégis rendelt: " + (x.get("idezet") or x.get("tipus") or ""),
                                idopont=_ido(x.get("idopont"))))
        elif not ok and (k.get("hangulat") == "pozitív" or any(not x.get("kezelve") for x in kifs)):
            x = next((x for x in kifs if not x.get("kezelve")), first_kif) or {}
            leggyengebb.append(dict(base, ok=("Megválaszolatlan kifogás: " + (x.get("idezet") or x.get("tipus") or ""))
                                    if x else "Pozitív hangulat, mégsem rendelt", idopont=_ido(x.get("idopont"))))

    nem_rendelt = tot.n - tot.kerte
    # Tölcsér: aki egy szakasz ELŐTT kiesett, az oda már nem jutott el.
    tolcser, maradt = [], kiertekelt
    for s in SZAKASZOK:
        tolcser.append({"szakasz": s, "eljutott": maradt, "kiesett": kieses.get(s, 0),
                        "kiesett_arany": _pct(kieses.get(s, 0), maradt)})
        maradt -= kieses.get(s, 0)
    kif_list = sorted(({"tipus": t, "n": e["n"], "arany": _pct(e["n"], kiertekelt),
                        "kezelve": _pct(e["kezelve"], e["n"]), "utana_rendelt": _pct(e["rendelt"], e["n"]),
                        "kezelve_rendelt": _pct(e["rendelt_kezelve"], e["kezelve"]),
                        "peldak": e["peldak"]} for t, e in kif.items()), key=lambda x: -x["n"])
    kerd_list = sorted(({"kerdes": e["kerdes"], "n": e["n"], "megvalaszolatlan": e["n"] - e["megvalaszolva"],
                         "peldak": e["peldak"]} for e in kerd.values()), key=lambda x: (-x["megvalaszolatlan"], -x["n"]))
    megmentheto.sort(key=lambda x: x["datum"], reverse=True)
    avg = (lambda xs: round(sum(xs) / len(xs)) if xs else None)
    return {
        "tipus": kind, "kulcs": key, "cimke": label, "kezdet": start, "veg": end,
        "elozo": shift(kind, key, -1), "kovetkezo": shift(kind, key, 1),
        "osszes": {"hivas": tot.n, "rendeles": tot.kerte, "konverzio": _pct(tot.kerte, tot.n),
                   "nem_rendelt": nem_rendelt, "kiertekelt": kiertekelt,
                   "atlag_hossz_rendelt": avg(hossz_kerte), "atlag_hossz_nem": avg(hossz_nem)},
        "statuszok": dict(statuszok),
        "konverzio": {"termek": _groups(by_termek), "ar": _groups(by_ar), "lista": _groups(by_lista),
                      "napszak": _groups(by_napszak, [n for _, _, n in NAPSZAKOK]),
                      "hossz": _groups(by_hossz, [n for _, _, n in HOSSZAK])},
        "napok": _groups(by_nap) and sorted((g.out(k) for k, g in by_nap.items()), key=lambda x: x["nev"]),
        "kifogasok": kif_list,
        "kerdesek": kerd_list[:40],
        "tolcser": tolcser,
        "kieses": dict(kieses),
        "kiegeszito": _groups(upsell, ["nem volt", "elfogadta", "elutasította"]),
        "dontes_okok": [{"ok": k, "n": n} for k, n in dontes_okok.most_common(15)],
        "hangulat": dict(hangulat),
        "megmentheto": megmentheto[:100],
        "legjobb": legjobb[:15],
        "leggyengebb": leggyengebb[:15],
        "jelentes": load_report(root, kind, key),
        "jelentes_fut": _running.get(f"{kind}_{key}", False),
        "jelentes_hiba": _errors.get(f"{kind}_{key}"),
    }


# ---------- MI-jelentés (időszakonként egy Claude-hívás) ----------
REPORT_SYSTEM = (
    "Magyar telefonos értékesítési elemző vagy. Egy termékértékesítő hívásokat bonyolító csapat (robot/operátor "
    "hívja az ügyfelet, aki rendel vagy nem) összesített adatait kapod egy időszakra: konverziós számok, a vásárlók "
    "kifogásai szó szerinti idézetekkel és azzal, hogy az operátor reagált-e rájuk, megválaszolatlan kérdések, hol "
    "esnek ki az ügyfelek a hívásban. A cél: a script fejlesztése, hogy a "
    "lehető legtöbb eladás jöjjön létre, tisztességesen (ne javasolj megtévesztést, nyomásgyakorlást vagy hamis "
    "állítást, egészségügyi ígéretet). Csak az adatokból következő, konkrét, kipróbálható javaslatot adj; ha kevés "
    "az adat, ezt mondd ki. Rövid, egyszerű magyar mondatokban írj, operátornak érthetően. A javasolt mondatok "
    "legyenek szó szerint elmondhatók.")

REPORT_SCHEMA = {
    "type": "object", "additionalProperties": False,
    "required": ["osszefoglalo", "fo_kifogasok", "megvalaszolatlan_kerdesek", "script_javaslatok", "kiprobalando",
                 "adat_megjegyzes"],
    "properties": {
        "osszefoglalo": {"type": "string", "description": "3-5 mondat: mi ment jól, mi nem, mi a legfontosabb teendő"},
        "fo_kifogasok": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["kifogas", "miert_fontos", "javasolt_valasz"],
            "properties": {"kifogas": {"type": "string"}, "miert_fontos": {"type": "string"},
                           "javasolt_valasz": {"type": "string", "description": "szó szerint elmondható válasz"}}}},
        "megvalaszolatlan_kerdesek": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["kerdes", "javasolt_valasz"],
            "properties": {"kerdes": {"type": "string"}, "javasolt_valasz": {"type": "string"}}}},
        "script_javaslatok": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["hol", "jelenleg", "javaslat", "indok"],
            "properties": {"hol": {"type": "string", "description": "a hívás melyik része"},
                           "jelenleg": {"type": "string", "description": "mi történik most ezen a ponton (az idézetek alapján)"},
                           "javaslat": {"type": "string", "description": "az új, szó szerint elmondható változat"},
                           "indok": {"type": "string", "description": "melyik adat alapján"}}}},
        "kiprobalando": {"type": "array", "items": {"type": "string"},
                         "description": "1-3 A/B teszt ötlet a következő időszakra"},
        "adat_megjegyzes": {"type": "string", "description": "mennyire megbízható ez az elemzés (mintaméret)"},
    },
}


def _report_dir(root: Path) -> Path:
    return Path(root) / "data" / "kiertekeles"


def load_report(root: Path, kind: str, key: str):
    p = _report_dir(root) / f"{kind}_{key}.json"
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:  # noqa: BLE001
        return None


def _compact(agg: dict) -> dict:
    """A Claude-nak küldött rövidített összesítés (kevés token)."""
    def gr(xs, n=8):
        return [{k: x[k] for k in ("nev", "hivas", "konverzio")} for x in xs[:n]]
    return {
        "idoszak": agg["cimke"], "osszes": agg["osszes"], "statuszok": agg["statuszok"],
        "konverzio": {k: gr(v) for k, v in agg["konverzio"].items()},
        "tolcser": agg["tolcser"], "kiegeszito_ajanlat": agg["kiegeszito"],
        "kifogasok": [{"tipus": x["tipus"], "db": x["n"], "kezelve_%": x["kezelve"], "utana_rendelt_%": x["utana_rendelt"],
                       "idezetek": [p["idezet"] + (" (rendelt)" if p["statusz"] == "Kérte" else "")
                                    for p in x["peldak"][:6] if p.get("idezet")]} for x in agg["kifogasok"][:10]],
        "kerdesek": [{"kerdes": x["kerdes"], "db": x["n"], "megvalaszolatlan": x["megvalaszolatlan"]}
                     for x in agg["kerdesek"][:20]],
        "dontes_okai": agg["dontes_okok"][:12],
    }


def _ai(cfg: dict):
    from .extract import ClaudeCliExtractor, Extractor
    ex = cfg.get("extraction") or {}
    prov = (ex.get("provider") or "api").lower()
    ecfg = (cfg.get("evaluation") or {})
    if prov in ("claude_code", "claude_cli"):
        return ClaudeCliExtractor(ex), ecfg.get("cli_model") or ex.get("summary_cli_model", "sonnet")
    if prov == "email_only":
        raise RuntimeError("A kiértékeléshez Claude kell (extraction.provider: claude_code vagy api).")
    return Extractor(ex), ecfg.get("model") or ex.get("summary_model", "claude-sonnet-5-5")


def limit_ok(cfg: dict = None) -> tuple:
    """Ne fogyassza a keretet, ha a feldolgozásnak kell: 5 órás ablak >= 80% (evaluation.limit_pct) vagy heti >= 90% esetén vár."""
    try:
        from . import usage_limits
        lim = usage_limits.get_cached() or {}
        for w in lim.get("windows") or []:
            u = w.get("utilization")
            if u is None:
                continue
            if w.get("key") == "five_hour" and u >= float(((cfg or {}).get("evaluation") or {}).get("limit_pct", 80)):
                return False, f"a Claude 5 órás kerete {u:.0f}%-on áll"
            if w.get("key", "").startswith("seven_day") and u >= 90:
                return False, f"a Claude heti kerete {u:.0f}%-on áll"
    except Exception:  # noqa: BLE001
        pass
    return True, ""


def report(stats, root: Path, cfg: dict, kind: str, key: str = "", force_limit=False) -> dict:
    agg = aggregate(stats, root, kind, key)
    key = agg["kulcs"]
    if agg["osszes"]["kiertekelt"] < 3 and kind == "nap":
        raise ValueError("Ehhez az időszakhoz még kevés kiértékelt hívás van (legalább 3 kell).")
    ok, why = limit_ok(cfg)
    if not ok and not force_limit:
        raise RuntimeError(f"Most nem készítem el, mert {why}. A rendelések feldolgozása az elsőbbség.")
    tag = f"{kind}_{key}"
    with _lock:
        if _running.get(tag):
            raise RuntimeError("Ez a jelentés már készül.")
        _running[tag] = True
    try:
        payload = {"osszesites": _compact(agg)}
        if kind in ("het", "honap"):
            # a napi jelentések összefoglalói (ha vannak) segítik a heti/havi képet
            napi = []
            d0, d1 = date.fromisoformat(agg["kezdet"][:10]), date.fromisoformat(agg["veg"][:10])
            while d0 < d1:
                r = load_report(root, "nap", d0.isoformat())
                if r and r.get("eredmeny"):
                    napi.append({"nap": d0.isoformat(), "osszefoglalo": r["eredmeny"].get("osszefoglalo")})
                d0 += timedelta(days=1)
            payload["napi_osszefoglalok"] = napi[:31]
        user = ("<adatok>\n" + json.dumps(payload, ensure_ascii=False) + "\n</adatok>\n"
                + f"Készítsd el a {agg['cimke']} időszak kiértékelését.")
        ai, model = _ai(cfg)
        res = ai._ask(REPORT_SYSTEM, user, REPORT_SCHEMA, model)
        out = {"tipus": kind, "kulcs": key, "cimke": agg["cimke"], "keszult": datetime.now().isoformat(timespec="seconds"),
               "hivas": agg["osszes"]["hivas"], "kiertekelt": agg["osszes"]["kiertekelt"], "model": model,
               "eredmeny": res}
        d = _report_dir(root)
        d.mkdir(parents=True, exist_ok=True)
        (d / f"{tag}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        return out
    finally:
        with _lock:
            _running.pop(tag, None)


_errors = {}


def report_async(stats, root, cfg, kind, key=""):
    """Háttérben készíti; a felület a jelentes_fut jelzőt és a kész fájlt figyeli."""
    key = period_range(kind, key)[0]
    tag = f"{kind}_{key}"
    if _running.get(tag):
        raise RuntimeError("Ez a jelentés már készül.")
    agg = aggregate(stats, root, kind, key)  # előellenőrzés, hogy a hibát rögtön lássa a felhasználó
    if agg["osszes"]["kiertekelt"] < 3:
        raise ValueError("Ehhez az időszakhoz még kevés kiértékelt hívás van (legalább 3 kell).")
    ok, why = limit_ok(cfg)
    if not ok:
        raise RuntimeError(f"Most nem készítem el, mert {why}. A rendelések feldolgozása az elsőbbség.")
    _errors.pop(tag, None)

    def run():
        try:
            report(stats, root, cfg, kind, key)
        except Exception as e:  # noqa: BLE001
            log.warning("Kiértékelés hiba (%s): %s", tag, e)
            _errors[tag] = str(e)[:300]
    threading.Thread(target=run, daemon=True, name="kiertekeles").start()
    return {"indult": True}


def last_error(kind, key):
    return _errors.get(f"{kind}_{period_range(kind, key)[0]}")


def auto_daily(stats, root, cfg):
    """Napi jelentés automatikusan, csendes órában (evaluation.auto_hour, alap 22): a mai napé 22 után,
    reggel pedig a tegnapié, ha az kimaradt. A main hurok hívja; ha a keret magas, egy óra múlva újra próbálja."""
    ecfg = cfg.get("evaluation") or {}
    if not ecfg.get("auto_daily", True):
        return
    now = datetime.now()
    hour = int(ecfg.get("auto_hour", 22))
    days = [(date.today() - timedelta(days=1)).isoformat()]
    if now.hour >= hour:
        days.append(date.today().isoformat())
    for d in days:
        tag = f"nap_{d}"
        if load_report(root, "nap", d) or _running.get(tag):
            continue
        last = _auto_tried.get(tag, 0)
        if now.timestamp() - last < 3600:
            continue
        _auto_tried[tag] = now.timestamp()
        try:
            report_async(stats, root, cfg, "nap", d)
            return
        except Exception as e:  # noqa: BLE001
            log.info("Napi kiértékelés (%s) most kihagyva: %s", d, e)


_auto_tried = {}

"""Vásárlók nézet: a rendelés-sorokból (táblázat vagy helyi adatok) ügyfelenkénti összesítés.

Ugyanaz az ügyfél: azonos telefonszám (utolsó 9 számjegy), vagy ha az hiányzik, azonos név + irányítószám.
"""
from collections import Counter
from datetime import datetime, timedelta

from .stats import Stats

STATUSES = ("Kérte", "Egyeztetni", "Bizonytalan", "Elutasítja")


def _products(termek: str):
    return [p.strip() for p in str(termek or "").split("+") if p.strip()]


def build(items, search="", segment="", sort="utolso", limit=200, offset=0, key=""):
    by = {}
    for it in items:
        k = it.get("ugyfel_kulcs") or Stats.customer_key(it.get("telefon"), it.get("vevo_nev"), it.get("iranyitoszam"))
        if k:
            by.setdefault(k, []).append(it)

    now = datetime.now()
    week_ago = (now - timedelta(days=7)).isoformat(timespec="seconds")
    custs = []
    for k, hist in by.items():
        hist = sorted(hist, key=lambda x: x.get("started_at") or "", reverse=True)
        last = hist[0]
        name = next((h.get("vevo_nev") for h in hist if h.get("vevo_nev")
                     and not str(h.get("vevo_nev")).lower().startswith("nem rendelte")), "") \
            or next((h.get("email_name") for h in hist if h.get("email_name")), "")
        kerte = [h for h in hist if h.get("statusz") == "Kérte"]
        st = Counter(h.get("statusz") or "–" for h in hist)
        prods = Counter(p for h in kerte for p in _products(h.get("termek")))
        osszeg = sum(Stats.price_num(h.get("ar")) for h in kerte)
        dates = [h.get("started_at") for h in hist if h.get("started_at")]
        addr_src = next((h for h in hist if h.get("cim") or h.get("telepules")), last)
        custs.append({
            "kulcs": k, "nev": name or "Ismeretlen név", "telefon": next((h.get("telefon") for h in hist if h.get("telefon")), ""),
            "iranyitoszam": addr_src.get("iranyitoszam", ""), "telepules": addr_src.get("telepules", ""),
            "cim": addr_src.get("cim", ""),
            "hivasok": len(hist), "rendelesek": len(kerte), "osszeg": osszeg,
            "atlag": round(osszeg / len(kerte)) if kerte else 0,
            "elutasitva": st.get("Elutasítja", 0), "fuggo": st.get("Egyeztetni", 0) + st.get("Bizonytalan", 0),
            "statuszok": dict(st),
            "elso": min(dates) if dates else None, "utolso": max(dates) if dates else None,
            "utolso_rendeles": max((h.get("started_at") or "" for h in kerte), default="") or None,
            "utolso_statusz": last.get("statusz") or "",
            "termekek": prods.most_common(),
            "lista": [{"id": h.get("message_id") or "", "datum": h.get("started_at"), "statusz": h.get("statusz"),
                       "termek": h.get("termek"), "ar": h.get("ar"), "sor": h.get("sheet_row"),
                       "megjegyzes": h.get("megjegyzes") or ""} for h in hist[:50]],
        })

    # összesítés (szűrés előtt)
    n = len(custs)
    vevok = [c for c in custs if c["rendelesek"]]
    total_value = sum(c["osszeg"] for c in custs)
    town = Counter(c["telepules"] for c in vevok if c["telepules"])
    prod_cust = Counter(p for c in vevok for p, _ in c["termekek"])
    summary = {
        "ugyfelek": n, "vevok": len(vevok),
        "visszatero": sum(1 for c in custs if c["hivasok"] > 1),
        "tobbszor_rendelt": sum(1 for c in custs if c["rendelesek"] > 1),
        "uj_7nap": sum(1 for c in custs if (c["elso"] or "") >= week_ago),
        "osszeg": total_value,
        "atlag_vevo": round(total_value / len(vevok)) if vevok else 0,
        "rendelesek": sum(c["rendelesek"] for c in custs),
        "konverzio": round(100 * len(vevok) / n) if n else 0,
        "top_telepules": town.most_common(8),
        "top_termek": prod_cust.most_common(8),
        "top_vevok": [{"kulcs": c["kulcs"], "nev": c["nev"], "osszeg": c["osszeg"], "rendelesek": c["rendelesek"]}
                      for c in sorted(vevok, key=lambda c: (-c["osszeg"], -c["rendelesek"]))[:8]],
        "eloszlas": {  # hány ügyfél rendelt 0, 1, 2, 3+ alkalommal
            "0": sum(1 for c in custs if c["rendelesek"] == 0),
            "1": sum(1 for c in custs if c["rendelesek"] == 1),
            "2": sum(1 for c in custs if c["rendelesek"] == 2),
            "3+": sum(1 for c in custs if c["rendelesek"] >= 3),
        },
    }

    s = (search or "").lower().strip()
    sd = "".join(ch for ch in s if ch.isdigit())
    res = []
    for c in custs:
        if key and c["kulcs"] != key:
            continue
        if segment == "vevo" and not c["rendelesek"]:
            continue
        if segment == "visszatero" and c["hivasok"] < 2:
            continue
        if segment == "tobbszor" and c["rendelesek"] < 2:
            continue
        if segment == "nem_rendelt" and c["rendelesek"]:
            continue
        if segment == "fuggo" and not c["fuggo"]:
            continue
        if s:
            hay = " ".join(str(c[x] or "") for x in ("nev", "telepules", "cim", "iranyitoszam")).lower() + " " + \
                " ".join(p for p, _ in c["termekek"]).lower()
            digits = "".join(ch for ch in str(c["telefon"] or "") if ch.isdigit())
            if s not in hay and not (len(sd) >= 4 and sd in digits):
                continue
        res.append(c)

    keys = {
        "utolso": lambda c: c["utolso"] or "",
        "rendelesek": lambda c: (c["rendelesek"], c["osszeg"]),
        "osszeg": lambda c: (c["osszeg"], c["rendelesek"]),
        "hivasok": lambda c: (c["hivasok"], c["utolso"] or ""),
    }
    if sort == "nev":
        res.sort(key=lambda c: c["nev"].lower())
    else:
        res.sort(key=keys.get(sort, keys["utolso"]), reverse=True)
    return {"summary": summary, "total": len(res), "rows": res[offset:offset + limit]}

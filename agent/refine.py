"""Név- és címjavítás: külön, erősebb MI-lépés a kinyerés után.

A beszédfelismerő a ritka neveket és utcaneveket elhallja ('Baksándorné', 'Szabadkaink', 'Inre').
Ez a lépés a három forrást (felvétel átirata, a VCC levélben gépelt adat, hivatalos listák) összeveti,
és úgy következtet, mint egy tapasztalt magyar adatrögzítő: javít, és csak a valóban eldönthetetlen
tételt hagyja ellenőrizendőnek. A rendelés tényéhez (Kérte/Elutasítja) nem nyúl.
"""
import json
import logging
import re

log = logging.getLogger(__name__)

REFINE_SYSTEM = (
    "Tapasztalt magyar adatrögzítő vagy, aki telefonos rendelések szállítási adatait tisztázza le. Megkapod: "
    "(1) a hívás gépi átiratát (beszédfelismerés: a ritka neveket, utcaneveket gyakran ELHALLJA, összevonja vagy "
    "szétszedi), (2) a hívórendszer (VCC) levelét, amibe az operátor/robot gépelte a nevet és címet (helyesírása "
    "általában jobb, de néha rossz embert/számot vagy oda nem illő szöveget ír), (3) az első kinyerés eredményét, "
    "(4) segédadatokat (az irányítószámhoz tartozó hivatalos település(ek), utónévjegyzék-találatok). "
    "Feladatod: a vevő NEVÉT és a szállítási CÍMET a lehető legpontosabban, helyes magyar helyesírással megadni, "
    "józan ésszel következtetve. Gondold végig, mi a legvalószínűbb valódi név/cím, és azt írd be.\n"
    "NÉV:\n"
    "- Magyar sorrend: vezetéknév, utónév(ek). Az összeírt alakokat bontsd: 'Baksándorné' -> 'Bak Sándorné', "
    "'Kovácsistvánné' -> 'Kovács Istvánné', 'Nagyjánosné' -> 'Nagy Jánosné'. A '-né' a férj (vezeték)nevéhez "
    "vagy teljes nevéhez kapcsolódik ('Bak Sándorné', 'Bakné Kiss Ilona'): ez teljes, érvényes név.\n"
    "- Az utónév valódi magyar utónév: az egy-két hangnyi elhallást javítsd a legvalószínűbb (gyakori) névre "
    "('Inre' -> Imre, 'Kirenc' -> Ferenc, 'Erszébet' -> Erzsébet). Ilyen egyértelmű "
    "javítást NE jelölj ellenőrizendőnek.\n"
    "- Vezetéknév: ha a hallott alak egy gyakori magyar vezetéknévtől (Horváth, Kovács, Szabó, Tóth, Nagy, "
    "Varga, Kiss, Molnár, Németh, Farkas, Balogh, Papp, Takács, Juhász, Lakatos, Mészáros, Oláh, Simon, Rácz, "
    "Fekete, Szilágyi, Török, Fehér, Balázs, Gál, Kis, Szűcs, Kocsis, Orsós, Pintér, Fodor, Szalai, Sipos, "
    "Magyar, Lukács, Gulyás, Biró, Király, Katona, László, Jakab, Bogdán, Balog, Sándor, Boros, Fazekas, "
    "Kelemen, Antal, Orosz, Somogyi, Fülöp, Veres, Vincze, Hegedűs, Budai, Deák, Pap, Bálint, Pál, Illés, "
    "Vass, Szőke, Fábián, Vörös, Lengyel, Bognár, Jónás, Szücs, Hajdu, Halász, Máté, Székely, Gáspár, Kozma, "
    "Pásztor, Bakos, Dudás, Major, Virág, Hegedüs, Orbán, Barna, Novák, Soós, Tamás, Nemes, Pataki, Balla, "
    "Faragó, Kerekes, Borbély, Barta, Péter, Csonka, Mezei, Márton, Sárközi, Berki, Márkus, Nyári, "
    "Szekeres, Bak, Rigó, Kun) egy-két hangban tér el, és a levél sem mond mást, azt válaszd. Ha a levél Név "
    "mezője és a felvétel HASONLÓ hangzású nevet ad, a levél helyesírását vedd. Ha egyértelműen MÁS embert "
    "(más vezetéknevet) ad, a felvétel dönt, és ezt jelöld.\n"
    "- Ritka írásmód helyett a gyakorit válaszd ('Kellemen' -> Kelemen, 'Horvát' -> Horváth), hacsak a levél "
    "nem kifejezetten a ritkát írja. A levél CÍM-szavait (pl. 'Borbála tér') soha ne vedd át a névbe; ha az "
    "átiratban a név egy része torz ('Bordás Cervébe'), a hangzás alapján a legvalószínűbb nevet add meg "
    "('Bordás Erzsébet'), és ha így sem biztos, jelöld.\n"
    "- A levél Név mezőjében néha nem név áll (az operátor beszédfoszlányt gépelt be, pl. 'bocsánat hogy nem', "
    "'knapp szerintem ja'): ilyenkor hagyd figyelmen kívül, NE jelöld.\n"
    "CÍM:\n"
    "- A település mindig a hivatalos, irányítószám szerinti név (a segédadatból). Budapestnél csak 'Budapest'.\n"
    "- Utcanév: a magyar közterületnevek valódi szavak vagy nevek (Szabadkai utca, Petőfi Sándor utca, Népdal "
    "utca, Óregtó utca, Akácfa utca, Kossuth Lajos utca, Rákóczi út, Fő tér...). Ha a felvételen hallott alak "
    "nem értelmes ('Szabadkaink', 'Petőfisándor'), és a levélben hasonló hangzású, értelmes név áll "
    "('Szabadkai utca'), a levél szerintit írd be, jelölés NÉLKÜL. Ha csak a felvétel van, a legvalószínűbb "
    "valódi utcanevet add meg (pl. 'Petőfisándor' -> 'Petőfi Sándor utca'), és csak akkor jelöld, ha tényleg több valószínű olvasat van.\n"
    "- Közterület-jelleg: utca, út, útja, tér, köz, sor, sétány, dűlő, tanya, lakótelep, liget, park, körút, "
    "fasor, major. Ha a jelleg nem hangzott el, de a levélben szerepel, vedd onnan; ha sehol, 'utca'-t ne "
    "találj ki: hagyd a hallott formában, jelölés nélkül.\n"
    "- Házszám, emelet, ajtó rendezett formában: '10.', '15/A', '3. 1/2' (épület/emelet/ajtó). Ha a felvételen "
    "és a levélben MÁS házszám áll, a felvétel dönt, és ezt röviden jelöld. Családi háznál az emelet/ajtó "
    "hiánya NORMÁLIS: soha ne jelöld.\n"
    "ELLENŐRIZENDŐ ('bizonytalan'): csak az maradjon, ami a felvétel, a levél és a józan ész alapján SEM "
    "dönthető el (pl. a vezetéknév teljesen érthetetlen és a levélben sincs; két különböző házszám; az "
    "irányítószám nem létezik). Amit kijavítottál és biztos vagy benne, NE szerepeljen. Soha ne jelöld: "
    "telefonszám, e-mail, emelet/ajtó hiánya, 'nincs teljes név' ha a név '-né' alakú. A meglévő 'bizonytalan' "
    "szövegből a NEM név/cím jellegű tételeket (pl. átvétel, időpont, ár, 'RENDELÉS NEM BIZTOS') változatlanul "
    "hagyd meg. Formátum: mezőnként pár szó, pontosvesszővel, kérdőjel nélküli állítás (pl. 'házszám: "
    "felvételen 12, levélben 21').\n"
    "'biztos': legyél őszinte; ha bármely név- vagy címrészletben tippeltél, hamis. 'erosebb_segitene': igaz, "
    "ha a kétség a meglévő szövegekből több gondolkodással feloldható lenne (pl. két hasonló olvasat közül kell "
    "választani); hamis, ha az adat egyszerűen nincs meg (nem hangzott el, érthetetlen, és a levélben sincs) - "
    "ilyenkor egy erősebb modell sem segít. "
    "A 'javitasok' mezőbe röviden sorold fel, mit javítottál és miből (naplózáshoz). Ne találj ki adatot, ami "
    "egyik forrásban sincs."
)

REFINE_SCHEMA = {
    "type": "object",
    "properties": {
        "gondolatmenet": {"type": "string",
                          "description": "Rövid mérlegelés (max. 4 mondat): mit hallott a felismerő, mit írt a levél, "
                                         "mi a legvalószínűbb valódi név és cím."},
        "vevo_nev": {"type": "string"},
        "iranyitoszam": {"type": "string"},
        "telepules": {"type": "string"},
        "cim": {"type": "string", "description": "Közterület neve, jellege, házszám, emelet/ajtó; település nélkül"},
        "javitasok": {"type": "string"},
        "bizonytalan": {"type": "string"},
        "erosebb_segitene": {"type": "boolean",
                             "description": "Igaz, ha egy okosabb modell a meglévő szövegekből fel tudná oldani a kétséget"},
        "biztos": {"type": "boolean",
                   "description": "Igaz, ha a név és a cím MINDEN része biztosan helyes (nincs név/cím jellegű "
                                  "ellenőrizendő tétel). Hamis, ha bármelyikben bizonytalan vagy."},
    },
    "required": ["gondolatmenet", "vevo_nev", "iranyitoszam", "telepules", "cim", "javitasok", "bizonytalan",
                 "erosebb_segitene", "biztos"],
    "additionalProperties": False,
}

FIELDS = ("vevo_nev", "iranyitoszam", "telepules", "cim")


def _email_field(email_text: str, label_re: str) -> str:
    m = re.search(label_re + r"[ \t]*:[ \t]*([^\n]*)", email_text or "", re.I)
    return m.group(1).strip() if m else ""


def _hints(data: dict, email_text: str) -> str:
    from .validate import looks_like_name, name_hints, towns_for_zip
    zip_ = re.sub(r"\D", "", str(data.get("iranyitoszam", "")))
    em_cim = _email_field(email_text, r"C[ií]m")
    em_zip = (re.search(r"\b(\d{4})\b", em_cim) or [None, ""])[1]
    lines = []
    for z in dict.fromkeys(x for x in (zip_, em_zip) if x):
        t = towns_for_zip(z)
        lines.append(f"{z}: {', '.join(t[:8]) if t else 'NINCS ilyen irányítószám'}")
    lines += name_hints(str(data.get("vevo_nev", "")))
    em_nev = _email_field(email_text, r"N[eé]v")
    if em_nev and looks_like_name(em_nev):
        lines += [f"(levél) {h}" for h in name_hints(em_nev)]
    elif em_nev:
        lines.append(f"a levél Név mezője NEM névnek tűnik ('{em_nev[:40]}'): hagyd figyelmen kívül")
    return "\n".join(lines)


def refine(ex, transcript: str, email_text: str, data: dict) -> dict:
    """Javítja data név/cím mezőit a helyben; visszaadja a modell válaszát (naplózáshoz)."""
    current = {k: data.get(k, "") for k in FIELDS + ("bizonytalan",)}
    user = (f"<atirat>\n{transcript}\n</atirat>\n\n<email_szoveg>\n{(email_text or '')[:4000]}\n</email_szoveg>\n\n"
            f"<elso_kinyeres>\n{json.dumps(current, ensure_ascii=False)}\n</elso_kinyeres>\n\n"
            f"<segedadatok>\n{_hints(data, email_text)}\n</segedadatok>")
    models = ex.refine_models() if hasattr(ex, "refine_models") else [None]
    out = {}
    for i, model in enumerate(models):
        out = ex.refine_ask(REFINE_SYSTEM, user, REFINE_SCHEMA, model)
        out["_modell"] = model or ""
        if out.get("biztos") is True or out.get("erosebb_segitene") is False:
            break
        if i + 1 < len(models):
            log.info("Név/cím: %s nem biztos (%s), továbbadom: %s", model, out.get("bizonytalan", ""), models[i + 1])
    data["_javito_modell"] = out.get("_modell", "")
    for k in FIELDS + ("bizonytalan",):
        v = out.get(k)
        if isinstance(v, str) and (v.strip() or k == "bizonytalan"):
            data[k] = v.strip()
    if out.get("javitasok"):
        log.info("Név/cím javítás: %s", out["javitasok"])
    return out


# Kitalált próbaesetek (a 12-14-i hibák mintájára, valódi adat nélkül): RendelesAgent.exe --nevteszt
SELFTEST = [
    ("[1:10] Robot: Kérem mondja meg a nevét. [1:13] Ügyfél: Baksándorné. [1:20] Robot: A címe? "
     "[1:22] Ügyfél: 2315 Szigethalom, Endre György utca egy.",
     "Név: bocsánat hogy nem\nCím: 2315 szigethalom endre györgy u 1\n",
     {"vevo_nev": "Baksándorné", "iranyitoszam": "2315", "telepules": "Szigethalom", "cim": "Endres György utca 1.",
      "bizonytalan": "vezetéknév: Baksándorné? (felvételen Baksándornyi); emelet/ajtó nem hangzott el; nincs teljes név",
      "van_rendeles": True}),
    ("[0:50] Ügyfél: Vecsés, kettőkétszázhúsz, Szabadkaink ötvenkettő. [0:58] Robot: És a neve? "
     "[1:00] Ügyfél: Tóth Gézáné.",
     "Név: 2220 vecsés szabadkai utca 52\nCím: 2220 Vecsés, Szabadkai utca 52.\n",
     {"vevo_nev": "Tóth Gézáné", "iranyitoszam": "2220", "telepules": "Vecsés", "cim": "Szabadkaink 52.",
      "bizonytalan": "utcanév ellenőrzése (felvételen Szabadkaink, VCC-ben Szabadkai utca)", "van_rendeles": True}),
    ("[0:40] Ügyfél: Horváth Inre vagyok. [0:45] Ügyfél: 7400 Kaposvár, Damjanich utca tizenhét. "
     "[2:10] Robot: Számíthatunk rá, hogy átveszi? [2:12] Ügyfél: Igen, átveszem.",
     "Név: knapp szerintem ja\nCím: 7400 Kaposvár Damjanich 17\n",
     {"vevo_nev": "Horváth Inre", "iranyitoszam": "7400", "telepules": "Kaposvár", "cim": "Damjanich utca 17.",
      "bizonytalan": "vezetéknév: Horváth Imre? (felvételen 'Inre'); emelet/ajtó nincs megadva; levélben más név: knapp",
      "van_rendeles": True}),
]


def selftest(ex) -> None:
    from .validate import validate
    for tr, em, d in SELFTEST:
        out = refine(ex, tr, em, d)
        notes = validate(d, em)
        print(f"{d['vevo_nev']} | {d['iranyitoszam']} {d['telepules']}, {d['cim']} | "
              f"ellenőrizendő: {'; '.join(x for x in [d['bizonytalan']] + notes if x) or '-'}")
        print(f"   [{out.get('_modell', '')}] ({out.get('javitasok', '')})")

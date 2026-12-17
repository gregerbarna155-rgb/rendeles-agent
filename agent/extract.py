"""Rendelési adatok kinyerése az átiratból a Claude API-val (strukturált JSON kimenet)."""
import json
import logging

log = logging.getLogger(__name__)

SYSTEM = (
    "Telefonos értékesítési hívások magyar nyelvű, gépi átiratából rendelési adatokat nyersz ki. "
    "Az átirat beszédfelismerésből származik, lehetnek benne félrehallások: a betűzött neveket, "
    "számokat, irányítószámokat rakd össze helyesen. Csak azt írd be, ami a beszélgetésben elhangzott; "
    "A '(újrahallgatva)' jelű sorokat a program a felvétel csendesnek tűnő részének újrahallgatásával nyerte vissza (a beszédfelismerő első körben kihagyta őket): ezek az ügyfél valódi válaszai, ugyanúgy vedd figyelembe őket, mint a többi sort. "
    "amit nem tudsz, hagyd üresen (ne találj ki adatot). Ha valami bizonytalan, írd le a "
    "'bizonytalan' mezőben röviden. Az e-mail tárgya a kampány adatait tartalmazza (termék, "
    "ártartomány, ajánlott ár, kimenetel): ezt használd támpontnak, de a beszélgetésben "
    "elhangzott tényleges rendelés (darabszám, ár) az irányadó. A beszédfelismerő a ritka "
    "vezetékneveket és településneveket gyakran elrontja: a települést az irányítószám alapján "
    "javítsd a valódi magyar településnévre (pl. '9090 panel halló' -> Pannonhalma). A nevet a "
    "legvalószínűbb magyar írásmóddal add meg, és ha nem egyértelmű, írd a 'bizonytalan' mezőbe. "
    "Ha az ügyfél egy kiegészítő ajánlatot (pl. második darab) elutasít, a rendelés az előzőleg "
    "elfogadott tételre szól. Az <email_szoveg> a hívórendszer (VCC) saját, gyakran pontatlan "
    "feljegyzése (Név, Cím, Telefonszáma, Értékesítési ár), amit az operátor gépel be, és GYAKRAN HIBÁS. "
    "Kiindulásnak használd (pl. a nevek, utcanevek helyesírásához), de a hangfelvétel az irányadó: ha a "
    "beszélgetésben egyértelműen más név, cím, házszám, darabszám vagy ár hangzik el, írd felül a "
    "felvétel szerint, és rendezett formában add meg (pl. 'első emelet kettő' -> '1/2'). Ha a felvétel "
    "nem egyértelmű, és a levél adata elképzelhető, maradj a levél adatánál, és írd a 'bizonytalan' "
    "mezőbe, mit kell ellenőrizni. A beszédfelismerés a keresztneveket is "
    "elhallhatja: valódi magyar utónevet adj meg (pl. 'Kirenc' -> Ferenc). A telefonszámot "
    "innen vedd. Ha a hívás végén a kiszállítás vagy a rendelés még egyeztetésre szorul (pl. "
    "kolléga visszahívja), a státusz 'Egyeztetni', és a megjegyzésbe írd az okát. "
    "STÁTUSZ SZABÁLY (külön kérdés az adatoktól!): 'Kérte' CSAK akkor, ha az ügyfél egyértelműen igent "
    "mondott a rendelésre ÉS az átvételre, és utána semmi nem mond ennek ellent. Ha igent mondott, de "
    "ellentmondó dolog hangzik el (pl. nem lesz otthon, meggondolja, másnak kell "
    "megkérdeznie), a státusz 'Egyeztetni', a megjegyzésbe az ok. Ha a felvételből nem dönthető el, "
    "rendelt-e, 'Bizonytalan'. Ha nemet mondott, 'Elutasítja' és van_rendeles hamis. Az, hogy egy név "
    "vagy cím rosszul érthető, NEM teszi kétessé a rendelést: az csak adat-ellenőrzés. "
    "RÖVIDSÉG: a 'megjegyzes' legfeljebb egy rövid mondat, csak ha valami eltér a szokásostól (különleges "
    "kérés, időpont, visszahívás, átvételi gond); a szokásos szöveget (díjmentes szállítás, 1-2 munkanap, "
    "ma feladva, elutasított kiegészítő ajánlat) NE írd bele, ilyenkor maradjon üres. A 'bizonytalan' "
    "mezőbe csak a ténylegesen ellenőrizendő adat kerüljön, mezőnként pár szóval, pontosvesszővel "
    "elválasztva (pl. 'vezetéknév: Radnódi?; házszám hiányzik'). Ne idézz érthetetlen átirat-részletet, "
    "ne magyarázz. Ne jelezd, hogy a telefonszám vagy e-mail nem hangzott el: a telefonszám a levélből "
    "jön, az e-mail pedig általában nincs. Ha minden adat rendben van, a 'bizonytalan' maradjon üres. ELŐSZÖR az 'operator_kerdes' mezőbe másold ki szó szerint az operátor/robot RENDELÉSI kérdését (pl. 'amennyiben küldhetem önnek a csomagot, erősítse meg igennel'; nem a bővítési ajánlatot), a 'valasz_idopont' mezőbe a válasz [p:mm] idejét, az 'ugyfel_valasza' mezőbe másold ki szó szerint (javítás nélkül) az ügyfél döntő válaszát (ne az operátor kérdését), és a 'valasz_jelentese' mezőben döntsd el: igen / nem / nem egyértelmű. A státusz ehhez igazodjon: 'nem' -> Elutasítja és van_rendeles hamis; 'nem egyértelmű' -> Bizonytalan; 'Kérte' csak 'igen' esetén lehet. A bővítési ajánlat (több darab) elutasítása NEM vonja vissza az alaprendelést: ilyenkor az alaprendelés termékét és árát írd be. Hiányzó/hiányos cím vagy házszám mellett, ha a rendelés megvan: 'Egyeztetni' (a megjegyzésbe: cím egyeztetése). Elutasításnál és ha nincs szállítási cím, a 'bizonytalan' maradjon üres. "
    "OPERÁTOR KÉRDÉS: az 'operator_kerdes' a RENDELÉSI kérdés szó szerint, ahogy az átiratban áll (tipikusan az "
    "első 'amennyiben küldhetem önnek a csomagot, erősítse meg igennel'), NEM az átvételi kérdés ('számíthatunk "
    "rá, hogy átveszi?') és nem a bővítési ajánlat; ne fogalmazd át, ne találj ki kérdést; a 'valasz_idopont' az "
    "erre adott válasz [p:mm] ideje. TERMÉK ÉS ÁR: a VÉGSŐ, az ügyfél által utoljára elfogadott csomag számít. Ha "
    "az ügyfél előbb elutasít egy bővítést, de a hívás végén az operátor mégis a nagyobb csomaggal zár, az "
    "ügyfél szava számít (alapcsomag, alapár), ez nem ok az egyeztetésre (lásd DÖNTÉSI SZABÁLYOK 3). EGYEZTETÉS OKA: "
    "'cím hiányos' csak akkor, ha az irányítószám, a település, a közterület vagy a házszám TÉNYLEG hiányzik "
    "(emelet/ajtó hiánya nem az); ha minden megvan, a cím nem ok az egyeztetésre. KIÉRTÉKELÉS: a "
    "'kiertekeles' mezőbe csak az ügyfél által TÉNYLEGESEN kimondott kifogásokat és kérdéseket írd (szó szerinti "
    "rövid idézettel és [p:mm] idővel); ha nem volt, üres lista. Ha az ügyfél a bővítést "
    "(pl. dupla csomag) elfogadta, és a robot megerősítette, az a végső termék és ár, akkor is, ha a levél vagy a "
    "tárgy más árat ír: ez NEM ok az egyeztetésre. ÁRAK: a termékek ára jellemzően 5 990, 6 990, 9 990, 17 990 Ft "
    "körüli; a beszédfelismerő ezeket gyakran elhallja ('599 forint', 'kilencezer-kilencszázkilencven'): az '599' "
    "valójában 5 990 Ft, nem szállítási díj (a szállítás díjtalan)."
)


# A 2026-12-16-i átvizsgálás (415 megjelölt sor kézi átnézése) tanulságai: ezek a helyzetek fölöslegesen
# kerültek Egyeztetni/Bizonytalan státuszba. Mindkét MI (kinyerés és második ellenőrzés) megkapja.
DONTESI_SZABALYOK = (
    " DÖNTÉSI SZABÁLYOK (tapasztalatból, a pontosságot nem lazítják): "
    "(1) ÁTVÉTEL: az UTOLSÓ átvételi kérdésre adott választ nézd (ha a robot újra rákérdez, pl. 'próbálja "
    "mindenképp átvenni, rendben?', az arra adott 'igen'/'rendben' számít). Az átirat a kérdést csonkán is "
    "hozhatja: a kérdés utáni első ügyfélmondatot keresd meg, mielőtt 'nincs válasz'-t mondasz. IGENNEK számít "
    "az igen + gyakorlati megjegyzés: 'igen, csak telefonáljanak előtte', 'délután 3 után', 'a párom / a "
    "feleségem / a szomszéd veszi át', 'mindig itthon vagyok', 'itthon vagyok, nem tudok menni' (mozgásában "
    "korlátozott, de otthon van), 'lassan érek a kapuhoz', 'igen, csak leteszem' (a hívás befejezése); az igen "
    "után a termékről, fizetésről, csalóktól való félelemről szóló mondat sem teszi kétessé. Az a feltétel sem "
    "kétség, ami maga az ígért szállítási idő ('ha 1-2 napon belül megjön'). KÉTES marad: nincs hallható "
    "válasz, 'nem tudom', 'nem leszek otthon', 'ha itthon leszek', 'majd meglátjuk', 'csak jövő héten', "
    "konkrét nap kizárása, ami az 1-2 munkanapba eshet. A robot 'köszönöm a megerősítést' mondata ÖNMAGÁBAN "
    "nem bizonyítja az igent (válasz nélkül is mondja). "
    "(2) VISSZAHÍVÁS csak akkor, ha a ROBOT ténylegesen visszahívást ígér a hívás végén (tipikusan: 'ebben az "
    "esetben a kolléganőm pár percen belül visszahívja, maradjon a telefon közelében'). NEM visszahívás: a "
    "robot kérdést hárító sablonmondata ('erre a kollégám a visszahíváskor válaszol') ha utána a hívás normál "
    "zárással folytatódik és az átvételre igen jött; az ügyfél kérése, hogy a futár hívja fel előtte (az "
    "megjegyzés); az ügyfél terve, hogy később még rendel. Ilyenkor az egyeztetes_oka ne legyen "
    "'visszahívás/időpont', és a megjegyzésbe ne írd a 'visszahív' szót. "
    "(3) DARABSZÁM: a TÁRGY és a levél ára csak a kampány alapára. Ha az ügyfél a bővítést (2 db / dupla "
    "csomag) EGYÉRTELMŰEN elfogadta ('legyen', 'igen, legyen', 'jó, legyen a kettő', 'kérem'), a bővített csomag "
    "és ára a végső AKKOR IS, ha a robot a zárásban tévesen a kisebbet mondta ('egy darabot fogunk küldeni'): "
    "ez NEM ellentmondás (a felhasználó szabálya). Ha a bővítést elutasította ('nem kérem', 'elég egy', 'csak "
    "ezt', 'majd később, ha beválik'), de a robot gépiesen a nagyobbal zárt, az alapcsomag és alapár a végső, ez "
    "sem ellentmondás. Egyetlen elhallott árszám ('9.090', '5090', '599 forint'), ha előtte/utána a szokásos ár "
    "hangzik el, nem ellentmondás. Valódi ellentmondás (Egyeztetni) csak az, ha a bővítésre adott válasz NEM "
    "egyértelmű ('lehet', 'lehet, igen', kérdés, nem hallható, zavaros), és a robot zárása mást mond: ilyenkor "
    "írd le az ellentmondást. "
    "(4) RENDELÉS: ha a rendelési igen nem hallható, de az ügyfél utána készségesen megadja a nevét és címét, "
    "a bővítésről nyilatkozik és az átvételre igent mond, a rendelés megvan ('igen'). Ha az első igen után "
    "kifejezetten visszamondja ('nem tartok rá igényt', 'hagyjuk', 'nem kérek semmit') és adatot sem ad, az "
    "'nem'. A 'nem kérdem, köszönöm' a 'nem kérem' elhallása. 'Megpróbálom', 'jó, megpróbáljuk' = igen. "
    "(5) CÍM: a házszámot és az irányítószámot a megismétlésnél is keresd meg, mielőtt hiányzónak jelölöd. "
    "Az elhallott utca- és településnevet ('Azekas' -> Fazekas, 'Sző út' -> Fő út) a létező névre javítsd, "
    "ha az irányítószám és a település biztos. A név írásmódja (Daróci/Daróczi) nem ok Egyeztetnire."
)


def _status_examples_block() -> str:
    """A kézi státuszjavítások (a döntő párbeszéddel) példaként a kinyerő és az ellenőrző MI-nek."""
    try:
        from .learn import status_examples
        ex = status_examples()
    except Exception:  # noqa: BLE001
        ex = ""
    if not ex:
        return ""
    return ("\n\n<korabbi_statusz_javitasok>\nA felhasználó korábbi hívásoknál ezeket a döntéseket javította kézzel "
            "(zárójelben a döntő kérdés és válasz abból a hívásból). Ezek csak példák: a mostani döntés a mostani "
            f"átiraton múlik, de a hasonló helyzeteket ugyanígy ítéld meg:\n{ex}\n</korabbi_statusz_javitasok>")


SYSTEM = SYSTEM + DONTESI_SZABALYOK


def _user_msg(transcript: str, email_text: str = "", subject: str = "") -> str:
    user = f"<atirat>\n{transcript}\n</atirat>" + _status_examples_block()
    if subject:
        user += f"\n\n<email_targy>\n{subject}\n</email_targy>"
    if email_text.strip():
        user += f"\n\n<email_szoveg>\n{email_text[:4000]}\n</email_szoveg>"
    return user


def _verify_msg(transcript: str) -> str:
    return f"<atirat>\n{transcript}\n</atirat>" + _status_examples_block()


# Második, független ellenőrzés: CSAK az átiratot kapja (a levél/tárgy "sikeres értékesítés" szövege nem befolyásolja)
VERIFY_SYSTEM = (
    "Egy magyar telefonos értékesítési hívás gépi átiratát kapod ([p:mm] időjelölésekkel). A '(újrahallgatva)' jelű sorokat a program a felvétel csendesnek tűnő részének újrahallgatásával nyerte vissza (a beszédfelismerő első körben kihagyta őket): ezek az ügyfél valódi válaszai, ugyanúgy vedd figyelembe őket, mint a többi sort. Egyetlen kérdésre "
    "válaszolj: MEGRENDELTE-E az ügyfél a terméket? A hívások szerkezete általában: (1) ajánlat, majd RENDELÉSI "
    "KÉRDÉS (pl. 'amennyiben küldhetem önnek a csomagot, erősítse meg egy határozott igennel'); (2) név és cím "
    "bekérése; (3) BŐVÍTÉSI ajánlat (több darab, drágább csomag); (4) ÁTVÉTELI kérdés ('számíthatunk rá, hogy át "
    "tudja venni?'). Szabályok: 'igen', ha az ügyfél a rendelési kérdésre igent mondott, és később nem vonta "
    "vissza a rendelést. A bővítési ajánlat elutasítása ('csak az elsőt kérem', 'nem kérem a többit') NEM "
    "vonja vissza az alaprendelést. Az átvételi kérdésre adott igen MEGERŐSÍTI a rendelést. Hiányzó vagy "
    "rosszul érthető cím, név, ár ADAT-hiba, nem a rendelés kérdése: emiatt NE mondj 'nem egyértelmű'-t. "
    "'nem', ha a rendelési kérdésre nemet mondott (és utána sem mondott igent), vagy kifejezetten "
    "visszamondta a rendelést. 'nem egyértelmű' csak akkor, ha valóban nem dönthető el, hogy kéri-e (pl. "
    "kitérő válasz, 'majd meglátom', 'meg kell kérdeznem'). Udvariassági 'igen' (pl. 'hall "
    "engem? - igen') nem számít. Az idézeteket szó szerint, javítás nélkül másold ki, pontosan úgy, ahogy az "
    "átiratban állnak. Az 'atveteli_valasz' csak akkor töltsd ki, ha az ügyfél válasza az átvételi kérdésre "
    "TÉNYLEG szerepel az átiratban (ha a felvétel a kérdés közben ér véget, vagy a válasz nem hallható, üres). "
    "A 'vegleges_ar' az utoljára elfogadott csomag teljes ára forintban, csak számjegyekkel (pl. 9990, 17990); "
    "az elhallott árakat értelmezd (pl. '599 forint' = 5990, a szállítás díjtalan); "
    "ha a hívás végén az operátor más csomaggal/árral zár, mint amit az ügyfél elfogadott, írd le az "
    "'ar_ellentmondas' mezőbe röviden, különben üres (ha nincs ellentmondás, ne írj bele semmit)."
) + DONTESI_SZABALYOK
VERIFY_SCHEMA = {
    "type": "object",
    "properties": {
        "operator_kerdes": {"type": "string", "description": "Az operátor/robot szó szerinti RENDELÉSI kérdése (amire az ügyfél dönt)"},
        "ugyfel_valasza": {"type": "string", "description": "Az ügyfél szó szerinti válasza a rendelési kérdésre"},
        "atveteli_valasz": {"type": "string", "description": "Az ügyfél szó szerinti válasza az átvételi kérdésre, ha volt"},
        "valasz_idopont": {"type": "string", "description": "A válasz [p:mm] időpontja"},
        "dontes": {"type": "string", "enum": ["igen", "nem", "nem egyértelmű"]},
        "indoklas": {"type": "string", "description": "Egy rövid mondat, ha nem 'igen'"},
        "vegleges_ar": {"type": "string", "description": "Az elfogadott csomag teljes ára Ft-ban, csak számjegyek"},
        "ar_ellentmondas": {"type": "string", "description": "Ellentmondás a csomag/ár körül, ha van; különben üres"},
        "bovites": {"type": "string", "enum": ["nem volt", "egyértelmű igen", "elutasította", "nem egyértelmű"],
                    "description": "Az ügyfél válasza a bővítési ajánlatra (több darab / dupla csomag)"},
        "robot_zarasa_elter": {"type": "string",
                               "description": "Ha a robot zárásában más darabszám/ár hangzik el, mint amit az ügyfél "
                                              "egyértelműen elfogadott: röviden, pl. 'a robot 1 db-ot mondott'; különben üres"},
        "atvetel": {"type": "string", "enum": ["igen", "feltételes", "nem", "nincs válasz", "nem hangzott el kérdés"],
                    "description": "Az UTOLSÓ átvételi kérdésre adott válasz jelentése a DÖNTÉSI SZABÁLYOK (1) szerint"},
        "felvetel_megszakad": {"type": "boolean",
                               "description": "Igaz, ha a felvétel a beszélgetés közben ér véget (a robot záró "
                                              "elköszönése előtt, pl. a cím bekérésénél vagy az átvételi kérdésnél)"},
        "cim_elhangzott": {"type": "string", "enum": ["igen", "részben", "nem"],
                           "description": "Elhangzott-e a felvételen a szállítási cím: igen = irányítószám vagy "
                                          "település ÉS utca+házszám; részben = csak egy része vagy érthetetlen; "
                                          "nem = az ügyfél egyáltalán nem mondott címet"},
    },
    "required": ["operator_kerdes", "ugyfel_valasza", "atveteli_valasz", "valasz_idopont", "dontes", "indoklas",
                 "vegleges_ar", "ar_ellentmondas", "bovites", "robot_zarasa_elter", "atvetel",
                 "felvetel_megszakad", "cim_elhangzott"],
    "additionalProperties": False,
}

def build_schema(fields: list) -> dict:
    # Sorrend számít: a modell előbb kikeresi az ügyfél igen/nem válaszát, és csak utána dönt a státuszról.
    props = {
        "operator_kerdes": {"type": "string",
                            "description": "Az operátor/robot SZÓ SZERINTI záró kérdése az átiratból, amire az ügyfél a "
                                           "döntő választ adta (pl. 'Akkor küldhetjük a csomagot?'). Ha nincs ilyen, üres."},
        "valasz_idopont": {"type": "string",
                           "description": "A döntő válasz időpontja a felvételen, az átirat [p:mm] jelöléséből (pl. '1:42')."},
        "ugyfel_valasza": {"type": "string",
                           "description": "Az ügyfél SZÓ SZERINTI döntő válasza az átiratból (legfeljebb 15 szó) arra, "
                                          "hogy kéri-e a terméket - akkor is, ha nemet mondott."},
        "valasz_jelentese": {"type": "string", "enum": ["igen", "nem", "nem egyértelmű"],
                             "description": "Az ugyfel_valasza jelentése: igen = kéri, nem = nem kéri."},
    }
    props.update({f["key"]: {"type": "string", "description": f.get("description", f.get("label", ""))}
                  for f in fields})
    props["ellenorizendo_reszek"] = {
        "type": "array",
        "description": "A 'bizonytalan' és az egyeztetési ok tételei a felvétel helyével ([p:mm] az átiratból), "
                       "hogy a felhasználó oda tudjon ugrani a hangfelvételben. Üres lista, ha nincs.",
        "items": {"type": "object",
                  "properties": {"mit": {"type": "string"}, "idopont": {"type": "string"}},
                  "required": ["mit", "idopont"], "additionalProperties": False}}
    props["egyeztetes_oka"] = {"type": "string",
                               "enum": ["nincs", "cím hiányos", "átvétel kétes", "visszahívás/időpont",
                                        "ár/mennyiség", "egyéb"],
                               "description": "Csak 'Egyeztetni' státusznál: a fő ok. Egyébként 'nincs'."}
    props["kiertekeles"] = {
        "type": "object",
        "description": "Hívás-kiértékelés a forgatókönyv javításához. CSAK az ügyfél által ténylegesen kimondott "
                       "kifogásokat és kérdéseket sorold fel; üres lista is jó.",
        "properties": {
            "kifogasok": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "tipus": {"type": "string", "enum": [
                        "drága", "nincs rá szükség", "már van / máshol vette", "gondolkodnia kell", "nem bízik",
                        "egészségügyi aggály", "szállítás / átvétel", "családtaggal egyeztet",
                        "nem érti / rossz hallás", "egyéb"]},
                    "idezet": {"type": "string", "description": "Szó szerint, röviden"},
                    "idopont": {"type": "string", "description": "[p:mm] az átiratból"},
                    "kezelve": {"type": "boolean", "description": "Az operátor/robot érdemben válaszolt rá"}},
                "required": ["tipus", "idezet", "idopont", "kezelve"], "additionalProperties": False}},
            "kerdesek": {"type": "array", "items": {
                "type": "object",
                "properties": {"kerdes": {"type": "string"}, "idopont": {"type": "string"},
                               "megvalaszolva": {"type": "boolean"}},
                "required": ["kerdes", "idopont", "megvalaszolva"], "additionalProperties": False}},
            "kieses_szakasz": {"type": "string", "enum": [
                "nem esett ki", "bemutatás", "ár", "szállítás / átvétel", "adatfelvétel", "kiegészítő ajánlat",
                "egyéb"]},
            "kiegeszito_ajanlat": {"type": "string", "enum": ["nem volt", "elfogadta", "elutasította"]},
            "dontes_oka": {"type": "string", "description": "Max. 12 szó"},
            "hangulat": {"type": "string", "enum": ["pozitív", "semleges", "negatív"]}},
        "required": ["kifogasok", "kerdesek", "kieses_szakasz", "kiegeszito_ajanlat", "dontes_oka", "hangulat"],
        "additionalProperties": False}
    props["van_rendeles"] = {"type": "boolean",
                             "description": "Igaz, ha a hívásban ténylegesen rendelés történt (valasz_jelentese = igen)"}
    props["bizonytalan"] = {"type": "string",
                            "description": "Ellenőrizendő adatok rövid felsorolása, magyarul, pár szóval"}
    return {"type": "object", "properties": props,
            "required": list(props.keys()), "additionalProperties": False}


class Extractor:
    def __init__(self, cfg: dict):
        import anthropic  # ANTHROPIC_API_KEY környezeti változóból olvassa
        self.client = anthropic.Anthropic()
        self.cfg = cfg
        self.schema = build_schema(cfg["fields"])

    def _ask(self, system: str, user: str, schema: dict, model: str = "") -> dict:
        resp = self.client.messages.create(
            model=model or self.cfg.get("model", "claude-sonnet-5-5"),
            max_tokens=self.cfg.get("max_tokens", 16000),
            system=system,
            output_config={"format": {"type": "json_schema", "schema": schema}},
            messages=[{"role": "user", "content": user}],
        )
        u = resp.usage
        _record_usage(u.input_tokens, u.output_tokens, getattr(u, "cache_read_input_tokens", 0) or 0,
                      getattr(u, "cache_creation_input_tokens", 0) or 0, None, model or self.cfg.get("model", ""))
        if resp.stop_reason == "refusal":
            raise RuntimeError("A Claude elutasította a kérést (refusal)")
        if resp.stop_reason == "max_tokens":
            raise RuntimeError("A válasz levágódott (max_tokens), növeld az extraction.max_tokens értékét")
        text = next((b.text for b in resp.content if b.type == "text"), None)
        if not text:
            raise RuntimeError("A Claude nem adott vissza strukturált választ")
        return json.loads(text)

    def extract(self, transcript: str, email_text: str = "", subject: str = "", model: str = "") -> dict:
        return self._ask(SYSTEM, _user_msg(transcript, email_text, subject), self.schema, model)

    def verify(self, transcript: str, model: str = "") -> dict:
        return self._ask(VERIFY_SYSTEM, _verify_msg(transcript), VERIFY_SCHEMA, model)

    def ask_text(self, system: str, user: str, model: str = "") -> str:
        resp = self.client.messages.create(
            model=model or self.cfg.get("summary_model", "claude-sonnet-5-5"), max_tokens=8000,
            system=system, messages=[{"role": "user", "content": user}])
        return "".join(b.text for b in resp.content if b.type == "text")

    def refine_models(self) -> list:
        return list(self.cfg.get("refine_models") or ["claude-sonnet-5-5", "claude-opus-5-5"])

    def escalation_model(self) -> str:
        """Erősebb modell a bizonytalan rendelési döntéshez (üres = nincs továbbadás)."""
        return str(self.cfg.get("decision_escalation_model", "claude-opus-5-5") or "")

    def refine_ask(self, system: str, user: str, schema: dict, model: str = None) -> dict:
        return self._ask(system, user, schema, model or self.refine_models()[0])


class FakeExtractor:
    """Teszt módhoz, ha nincs API kulcs: egyszerű, kulcsszavas kitöltés."""
    def __init__(self, cfg):
        self.cfg = cfg

    def extract(self, transcript: str, email_text: str = "", subject: str = "") -> dict:
        out = {f["key"]: "" for f in self.cfg["fields"]}
        out.update(megjegyzes="(KAMU kinyerés, teszt mód API kulcs nélkül)",
                   bizonytalan="teszt", van_rendeles=True)
        return out


def _record_usage(in_tok, out_tok, cache_read, cache_write, cost, model):
    """Token-felhasználás a kezelőfelület statisztikájához (hiba itt soha ne állítsa meg a feldolgozást)."""
    try:
        from .stats import STATS
        STATS.add_usage(in_tok or 0, out_tok or 0, cache_read or 0, cache_write or 0, cost, model)
        log.info("Claude tokenek: be %s (+gyorsítótár %s/%s), ki %s", in_tok, cache_read, cache_write, out_tok)
    except Exception as e:  # noqa: BLE001
        log.debug("Token statisztika hiba: %s", e)


def _json_from_text(text: str) -> dict:
    text = (text or "").strip()
    if text.startswith("```"):
        text = text.strip("`")
        text = text[text.find("{"):]
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < 0:
        raise RuntimeError(f"Nem JSON választ kaptam: {text[:200]}")
    return json.loads(text[start:end + 1])


class ClaudeCliExtractor:
    """Kinyerés a gépre telepített Claude Code programmal (claude -p), a saját Claude
    előfizetéssel, API kulcs nélkül. Teszteléshez / saját gépre való; ügyfélnél az API ajánlott."""

    def __init__(self, cfg: dict):
        import shutil
        self.cfg = cfg
        self.schema = build_schema(cfg["fields"])
        cmd = cfg.get("claude_cli_command") or "claude"
        self.exe = shutil.which(cmd)
        if not self.exe:
            raise RuntimeError("Nem találom a Claude Code programot (claude). Telepítsd: "
                               "https://claude.com/claude-code, majd jelentkezz be egyszer a 'claude' paranccsal.")

    def _ask(self, system: str, user: str, schema: dict, model: str = "") -> dict:
        import os
        import subprocess
        import tempfile
        user += ("\n\nVálaszolj KIZÁRÓLAG egyetlen JSON objektummal (semmi más szöveg), "
                 "amely pontosan ennek a JSON sémának felel meg:\n"
                 + json.dumps(schema, ensure_ascii=False))
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(system)
            sys_file = f.name
        try:
            args = [self.exe, "-p", "--output-format", "json", "--tools", "",
                    "--system-prompt-file", sys_file,
                    "--model", model or self.cfg.get("claude_cli_model", "sonnet")]
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            p = subprocess.run(args, input=user, capture_output=True, text=True, encoding="utf-8",
                               timeout=self.cfg.get("claude_cli_timeout_seconds", 300),
                               creationflags=flags)
        finally:
            os.unlink(sys_file)
        try:
            out = json.loads(p.stdout)
        except Exception:
            raise RuntimeError(f"Claude Code hiba (kód {p.returncode}): {(p.stderr or p.stdout)[:300]}")
        u = out.get("usage") or {}
        model = next(iter(out.get("modelUsage") or {}), "") or model or self.cfg.get("claude_cli_model", "sonnet")
        _record_usage(u.get("input_tokens", 0), u.get("output_tokens", 0), u.get("cache_read_input_tokens", 0),
                      u.get("cache_creation_input_tokens", 0), out.get("total_cost_usd"), model)
        if out.get("is_error"):
            raise RuntimeError(f"Claude Code hiba: {str(out.get('result'))[:300]} "
                               "(be vagy jelentkezve? futtasd egyszer a 'claude' parancsot)")
        if isinstance(out.get("structured_output"), dict):
            return out["structured_output"]
        return _json_from_text(out.get("result", ""))

    def extract(self, transcript: str, email_text: str = "", subject: str = "", model: str = "") -> dict:
        return self._ask(SYSTEM, _user_msg(transcript, email_text, subject), self.schema, model)

    def verify(self, transcript: str, model: str = "") -> dict:
        return self._ask(VERIFY_SYSTEM, _verify_msg(transcript), VERIFY_SCHEMA, model)

    def ask_text(self, system: str, user: str, model: str = "") -> str:
        """Egyszeri, szabad szöveges kérés (pl. napi kiértékelés összefoglalója). Hibánál RuntimeError."""
        import os
        import subprocess
        import tempfile
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8") as f:
            f.write(system)
            sys_file = f.name
        try:
            p = subprocess.run([self.exe, "-p", "--output-format", "json", "--tools", "", "--system-prompt-file",
                                sys_file, "--model", model or self.cfg.get("summary_cli_model", "sonnet")],
                               input=user, capture_output=True, text=True, encoding="utf-8",
                               timeout=self.cfg.get("claude_cli_timeout_seconds", 300),
                               creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        finally:
            os.unlink(sys_file)
        out = json.loads(p.stdout or "{}")
        if out.get("is_error") or "result" not in out:
            raise RuntimeError(f"Claude Code hiba: {str(out.get('result') or p.stderr)[:300]}")
        return out["result"]

    def refine_models(self) -> list:
        return list(self.cfg.get("refine_cli_models") or ["sonnet", "opus"])

    def escalation_model(self) -> str:
        """Erősebb modell a bizonytalan rendelési döntéshez (üres = nincs továbbadás)."""
        return str(self.cfg.get("decision_escalation_cli_model", "opus") or "")

    def refine_ask(self, system: str, user: str, schema: dict, model: str = None) -> dict:
        return self._ask(system, user, schema, model or self.refine_models()[0])


class EmailOnlyExtractor:
    """MI nélküli kinyerés: csak a VCC levél mezőiből (Név, Cím, Ár) és a tárgyból.
    Végső tartalék, ha sem API kulcs, sem Claude Code nincs. A státuszt nem tudja, ezért 'Bizonytalan'."""

    def __init__(self, cfg: dict):
        self.cfg = cfg

    def extract(self, transcript: str, email_text: str = "", subject: str = "") -> dict:
        import re
        out = {f["key"]: "" for f in self.cfg["fields"]}

        def field(label):
            m = re.search(label + r"\s*:\s*(.+)", email_text or "", re.I)
            return m.group(1).strip() if m else ""

        out["vevo_nev"] = field(r"N[eé]v")
        cim = field(r"C[ií]m")
        m = re.search(r"\b(\d{4})\s*,?\s*([A-ZÁÉÍÓÖŐÚÜŰ][\wáéíóöőúüű\-]+)\s*,?\s*(.*)", cim)
        if m:
            out["iranyitoszam"], out["telepules"], out["cim"] = m.group(1), m.group(2), m.group(3).strip(" ,")
        else:
            out["cim"] = cim
        ar = re.sub(r"[^\d]", "", field(r"[ÉE]rt[eé]k[eé]s[ií]t[eé]si [aá]r"))
        if ar:
            out["ar"] = f"{int(ar):,} Ft".replace(",", " ")
        m = re.search(r"vonalon\s*-\s*([^-]+?)\s*-", subject or "", re.I)
        if m and "termek" in out:
            out["termek"] = m.group(1).strip()
        out["statusz"] = "Bizonytalan"
        if "megjegyzes" in out:
            out["megjegyzes"] = "(Csak a levélből kitöltve, MI nélkül: ellenőrizni a hangfelvétel alapján)"
        out["bizonytalan"] = "MI nélküli kitöltés"
        out["van_rendeles"] = True
        return out


import re as _re

_UNAVAILABLE = _re.compile(r"not logged in|log ?in|/login|authenticat|oauth|token (has )?expired|usage limit|"
                           r"rate.?limit|limit (reached|exceeded)|credit|quota|overloaded|nincs telep|"
                           r"Nem találom a Claude", _re.I)


class ClaudeUnavailable(RuntimeError):
    """A Claude most nem érhető el (nincs belépve, elfogyott a keret...): a levél várjon, ne kerüljön be rossz sor."""


class _LazyCli:
    """ClaudeCliExtractor, ami a Claude Code-ot hívásonként keresi meg: ha közben telepítik, újraindítás nélkül is
    működik. Ha nincs, ClaudeUnavailable-t dob (a levél vár), nem ír be csak-levél alapú sort."""

    def __init__(self, cfg: dict):
        self.cfg, self._x = cfg, None

    def _get(self):
        if self._x is None:
            try:
                self._x = ClaudeCliExtractor(self.cfg)
            except RuntimeError as e:
                raise ClaudeUnavailable(f"Nincs telepítve a Claude Code: {e}") from e
        return self._x

    def extract(self, *a, **k):
        return self._get().extract(*a, **k)

    def verify(self, *a, **k):
        return self._get().verify(*a, **k)

    def refine_models(self):
        return self._get().refine_models()

    def escalation_model(self):
        return self._get().escalation_model()

    def ask_text(self, *a, **k):
        return self._get().ask_text(*a, **k)

    def refine_ask(self, *a):
        return self._get().refine_ask(*a)


class FallbackExtractor:
    """Előbb az elsődleges kinyerőt próbálja, hiba esetén a levél alapú tartalékot."""

    def __init__(self, primary, fallback):
        self.primary, self.fallback = primary, fallback

    def extract(self, transcript: str, email_text: str = "", subject: str = "", model: str = "") -> dict:
        if model:  # továbbadás erősebb modellnek: itt nincs csak-levél tartalék (hiba esetén az első döntés marad)
            return self.primary.extract(transcript, email_text, subject, model=model)
        try:
            return self.primary.extract(transcript, email_text, subject)
        except Exception as e:
            if isinstance(e, ClaudeUnavailable) or _UNAVAILABLE.search(str(e)):
                if not self.primary.cfg.get("email_only_when_unavailable", False):
                    raise ClaudeUnavailable(str(e)) from e
            log.warning("MI kinyerés nem sikerült (%s), csak a levélből töltöm ki", e)
            return self.fallback.extract(transcript, email_text, subject)

    def verify(self, transcript: str, model: str = "") -> dict:
        return self.primary.verify(transcript, model=model) if model else self.primary.verify(transcript)

    def ask_text(self, system: str, user: str, model: str = "") -> str:
        try:
            return self.primary.ask_text(system, user, model)
        except Exception as e:
            if isinstance(e, ClaudeUnavailable) or _UNAVAILABLE.search(str(e)):
                raise ClaudeUnavailable(str(e)) from e
            raise

    def refine_models(self) -> list:
        return self.primary.refine_models()

    def escalation_model(self) -> str:
        return self.primary.escalation_model()

    def refine_ask(self, system: str, user: str, schema: dict, model: str = None) -> dict:
        return self.primary.refine_ask(system, user, schema, model)


def make_extractor(cfg: dict):
    """extraction.provider: api (Claude API kulcs) | claude_code (saját gépen, előfizetéssel) | email_only"""
    prov = (cfg.get("provider") or "api").lower()
    if prov == "email_only":
        return EmailOnlyExtractor(cfg)
    if prov in ("claude_code", "claude_cli"):
        return FallbackExtractor(_LazyCli(cfg), EmailOnlyExtractor(cfg))
    return Extractor(cfg)

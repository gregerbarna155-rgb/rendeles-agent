"""A státuszdöntés szabályai (kitalált adatokkal, valódi ügyféladat nélkül).
Futtatás: python -m pytest tests"""
from agent.main import apply_validation, _conflict_text

ATIRAT = ("[1:40] Ha kiküldhetem önnek is a csomagot, most kérem erősítse meg egy határozott igennel.\n"
          "[1:45] Igen, kérem.\n[3:50] Át tudja venni a csomagot? Erősítse meg igennel.\n[3:55] Igen, át tudom venni.\n")


def _data(**kw):
    d = {"operator_kerdes": "Ha kiküldhetem önnek is a csomagot, most kérem erősítse meg egy határozott igennel.",
         "ugyfel_valasza": "Igen, kérem.", "valasz_jelentese": "igen", "valasz_idopont": "1:45",
         "statusz": "Kérte", "egyeztetes_oka": "nincs", "van_rendeles": True,
         "vevo_nev": "Minta Erzsébet", "iranyitoszam": "1234", "telepules": "Mintafalva",
         "cim": "Próba utca 5.", "termek": "Spray", "ar": "5 990 Ft", "megjegyzes": "", "bizonytalan": "",
         "_atirat": ATIRAT,
         "_ellenorzes": {"dontes": "igen", "atveteli_valasz": "Igen, át tudom venni.", "vegleges_ar": "5990",
                         "ar_ellentmondas": "", "indoklas": ""}}
    d.update(kw)
    return d


CFG = {"validation": {"enabled": False}}


def test_nincs_ellentmondas_szoveg_nem_ellentmondas():
    assert _conflict_text({"ar_ellentmondas": "Nincs ellentmondás."}) == ""
    assert _conflict_text({"ar_ellentmondas": "nincs"}) == ""
    assert _conflict_text({"ar_ellentmondas": "2 db-ot fogadott el, a robot 1 db-bal zárt"})


def test_nincs_ellentmondas_szoveg_mellett_kerte():
    d = _data()
    d["_ellenorzes"]["ar_ellentmondas"] = "Nincs ellentmondás, a robot 2 üveggel zárt."
    apply_validation(CFG, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Kérte"


def test_darab_ellentmondas_alapbol_egyeztetni():
    d = _data()
    d["_ellenorzes"]["ar_ellentmondas"] = "2 db-ot fogadott el, a robot 1 db-bal zárt"
    apply_validation(CFG, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Egyeztetni"


def test_darab_ellentmondas_kisebb_szaballyal_kerte():
    d = _data()
    d["_ellenorzes"]["ar_ellentmondas"] = "2 db-ot fogadott el, a robot 1 db-bal zárt"
    apply_validation(dict(CFG, rules={"darab_ellentmondas": "kisebb"}), d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Kérte"
    assert "DARAB:" in d["megjegyzes"]


def test_darab_ellentmondas_kisebb_szaballyal_de_mas_ar_egyeztetni():
    # ha a két MI más árat adott, nem tudjuk, melyik a kisebb csomag: ember dönt
    d = _data(ar="9 990 Ft")
    d["_ellenorzes"]["ar_ellentmondas"] = "2 db-ot fogadott el, a robot 1 db-bal zárt"
    apply_validation(dict(CFG, rules={"darab_ellentmondas": "kisebb"}), d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Egyeztetni"


def test_atveteli_valasz_nelkul_egyeztetni():
    d = _data()
    d["_ellenorzes"]["atveteli_valasz"] = ""
    apply_validation(CFG, d, "")
    assert d["statusz"] == "Egyeztetni"


def test_iranyitoszam_potlasa_a_statuszdontes_elott(monkeypatch):
    import agent.validate as v
    monkeypatch.setattr(v, "_ZIP", {"9999": ["Egyzipfalva"]})
    monkeypatch.setattr(v, "_NAMES", {})
    monkeypatch.setattr(v, "_TOWN_ZIPS", None)
    d = _data(iranyitoszam="", telepules="Egyzipfalva")
    apply_validation({"validation": {"enabled": True}}, d, "")
    assert d["iranyitoszam"] == "9999"
    assert d["statusz"] == "Kérte"

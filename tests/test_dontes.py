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


def test_bizonytalan_bovites_egyeztetni():
    d = _data()
    d["_ellenorzes"].update(ar_ellentmondas="a 2 db-ra 'lehet, igen', a robot 1 db-bal zárt", bovites="nem egyértelmű")
    apply_validation(CFG, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Egyeztetni"


def test_egyertelmu_bovites_robot_kisebbel_zart_kerte_ket_darab():
    d = _data(termek="2 db Spray", ar="9 990 Ft")
    d["_ellenorzes"].update(vegleges_ar="9990", bovites="egyértelmű igen", robot_zarasa_elter="a robot 1 db-ot mondott")
    apply_validation(CFG, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Kérte"
    assert d["ar"] == "9 990 Ft"
    assert "DARAB:" in d["megjegyzes"]


def test_megszakadt_felvetel_egyeztetni_okkal():
    d = _data(statusz="Egyeztetni", egyeztetes_oka="cím hiányos", cim="", iranyitoszam="", telepules="")
    d["_ellenorzes"].update(atveteli_valasz="", atvetel="nem hangzott el kérdés", felvetel_megszakad=True,
                            cim_elhangzott="nem")
    apply_validation(CFG, d, "")
    assert d["statusz"] == "Egyeztetni"
    assert d["van_rendeles"] is True
    assert d["megjegyzes"].startswith("EGYEZTETNI: a felvétel megszakad")


def test_feltételes_atvetel_egyeztetni():
    d = _data()
    d["_ellenorzes"].update(atveteli_valasz="Ha itthon leszek.", atvetel="feltételes")
    d["_atirat"] = ATIRAT.replace("Igen, át tudom venni.", "Ha itthon leszek.")
    apply_validation(CFG, d, "")
    assert d["statusz"] == "Egyeztetni"
    assert d["van_rendeles"] is True
    assert d["megjegyzes"].startswith("EGYEZTETNI: az átvételt nem erősítette meg (feltételes")


def test_visszahivas_marad_egyeztetni():
    d = _data(statusz="Egyeztetni", egyeztetes_oka="visszahívás/időpont", megjegyzes="a kolléganő visszahívja")
    d["_ellenorzes"].update(atveteli_valasz="", atvetel="nincs válasz")
    apply_validation(CFG, d, "")
    assert d["statusz"] == "Egyeztetni"
    assert d["megjegyzes"].startswith("VISSZAHÍVNI")


def test_megszakadt_felvetel_adatai_megmaradnak_ha_a_kinyeres_nem_rendelesnek_vette():
    d = _data(statusz="Egyeztetni", van_rendeles=False)
    d["_ellenorzes"].update(atveteli_valasz="", atvetel="nem hangzott el kérdés", felvetel_megszakad=True)
    apply_validation(CFG, d, "")
    assert d["statusz"] == "Egyeztetni"
    assert d["van_rendeles"] is True
    assert d["vevo_nev"] == "Minta Erzsébet" and d["cim"] == "Próba utca 5."


def test_nem_kerte_szabaly_kikapcsolhato():
    d = _data()
    d["_ellenorzes"].update(atveteli_valasz="", atvetel="nincs válasz")
    apply_validation(dict(CFG, rules={"nem_kerte_szabaly": False}), d, "")
    assert d["statusz"] == "Egyeztetni"
    assert "EGYEZTETNI:" not in d["megjegyzes"]


def test_regi_ellenorzes_uj_mezok_nelkul_egyeztetni():
    # ha a második ellenőrzés nem adja az új mezőket (pl. hiba), marad a régi, óvatos működés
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


def test_nev_nelkul_egyeztetni():
    d = _data(vevo_nev="")
    apply_validation(CFG, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Egyeztetni"
    assert d["megjegyzes"].startswith("EGYEZTETNI: a vevő neve nem hangzott el")
    assert d["cim"] == "Próba utca 5." and d["van_rendeles"]


def test_nevvel_marad_kerte():
    d = _data()
    apply_validation(CFG, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Kérte"


def test_nev_szabaly_kikapcsolhato():
    d = _data(vevo_nev="")
    apply_validation({"validation": {"enabled": False}, "rules": {"nev_hiany_egyeztetni": False}}, d, "Értékesítési ár: 5990 Ft")
    assert d["statusz"] == "Kérte"

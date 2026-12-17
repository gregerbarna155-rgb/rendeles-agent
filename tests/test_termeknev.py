"""Egységes termékmegnevezés (kitalált adatokkal). Futtatás: python -m pytest tests"""
from agent.termeknev import egysegesit

ART = "FEJLESZTETT - Sikeres értékesítés - bejövő vonalon - Articsóka + Halkollagén - 9990-17990 ft - 9990 - TÖRZS - átveszi?:"
FUZ = "ÚJ - Sikeres értékesítés - bejövő vonalon - Fűzfa spray + Kollagén zselé - 9990-17990 ft - 9990 - TÖRZS - átveszi?:"
KOL = "FEJLESZTETT - Sikeres értékesítés - bejövő vonalon - Kollagén zselé + Kollagén balzsam - 9990-17990 ft - 9990 - átveszi?:"
SPR = "FEJLESZTETT - Sikeres értékesítés - bejövő vonalon - Spray - 5990-9990 ft - 5990 - átveszi?:"


def test_szimpla_articsoka():
    for t in ("Halkollagén + Articsóka nektár", "Articsóka + Halkollagén", "Halkollagén és articsóka nektár csomag"):
        assert egysegesit(t, "9 990 Ft", ART) == "Articsóka nektár + Halkollagén"


def test_dupla_articsoka():
    for t in ("2 db Halkollagén + 2 db Articsóka nektár", "2 db Articsóka + Halkollagén csomag",
              "2 db csomag (2 db Halkollagén + 2 db Articsóka nektár)"):
        assert egysegesit(t, "17 990 Ft", ART) == "2db Articsóka nektár + 2db Halkollagén"
    # ár és szöveg ellentmond: marad, ahogy az MI írta
    assert egysegesit("Articsóka + Halkollagén", "17 990 Ft", ART) == "Articsóka + Halkollagén"


def test_tobbi_kampany():
    assert egysegesit("Fűzfakéregspré + kollagén zselé", "9 990 Ft", FUZ) == "Fűzfa spray + Kollagén zselé"
    assert egysegesit("2 db Kollagén zselé, 2 db Fűzfakéreg spray", "17 990 Ft", FUZ) == \
        "2db Fűzfa spray + 2db Kollagén zselé"
    assert egysegesit("Kollagén csomag (balzsam + zselé)", "9 990 Ft", KOL) == "Kollagén zselé + Kollagén balzsam"
    assert egysegesit("2 db Spray", "9 990 Ft", SPR) == "2db Spray"


def test_ellentmondas_vagy_mas_termek_valtozatlan():
    assert egysegesit("2 db Spray", "5 990 Ft", SPR) == "2 db Spray"
    assert egysegesit("Kollagén csomag (balzsam + zselé)", "9 990 Ft", SPR) == "Kollagén csomag (balzsam + zselé)"
    assert egysegesit("3 db Spray", "14 990 Ft", SPR) == "3 db Spray"
    assert egysegesit("", "", ART) == ""
    assert egysegesit("Spray", "5 990 Ft", "") == "Spray"


def test_kikapcsolhato_es_atnevezheto():
    assert egysegesit("Articsóka + Halkollagén", "9 990 Ft", ART, {"termeknev": {"enabled": False}}) == \
        "Articsóka + Halkollagén"
    assert egysegesit("2 db Spray", "9 990 Ft", SPR, {"termeknev": {"dupla_elotag": "2 db ", "nevek": {"Spray": "Ízületi spray"}}}) == \
        "2 db Ízületi spray"

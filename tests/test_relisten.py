"""Az elnyelt rövid válaszok újrahallgatásának szabályai (kitalált átiratokkal, modell nélkül).
Futtatás: python -m pytest tests"""
from agent.relisten import MARK, accept_segment, find_windows, fmt_line, merge_lines, words_in_gap

Q_RENDELES = "ha kiküldhetem önnek is a csomagot, most kérem erősítse meg egy határozott érthető igennel."
Q_ATVETEL = "Kérem erősítse meg egy határozott érthető igennel."


def test_elnyelt_igen_utan_ujrahallgat():
    segs = [(100.0, 105.0, Q_RENDELES), (106.0, 110.0, "Köszönöm a bizalmát. A rendelés véglegesítéséhez...")]
    w = find_windows(segs, segs[-1][1] + 5)
    assert len(w) == 1
    a, b, why, g0, g1 = w[0]
    assert a < 105.0 and b > 106.0 and why == "döntés" and (g0, g1) == (105.0, 106.0)


def test_meglevo_valasznal_nem_hallgat_ujra():
    segs = [(100.0, 105.0, Q_RENDELES), (105.5, 106.0, "Igen."), (106.5, 110.0, "Köszönöm a bizalmát.")]
    assert find_windows(segs, segs[-1][1] + 5) == []


def test_robot_folytatja_a_kerdest_nem_hallgat_ujra():
    segs = [(200.0, 204.0, "hogy akkor egy-két munkanapon belül garantáltan át tudja venni ezt a csomagot?"),
            (204.5, 207.0, Q_ATVETEL), (207.5, 208.0, "Igen."), (209.0, 212.0, "Köszönöm szépen a megerősítést.")]
    assert find_windows(segs, segs[-1][1] + 5) == []


def test_nev_kerdes_utan_ujrahallgat():
    segs = [(124.0, 126.0, "Szükségem lenne a teljes nevére."), (127.0, 128.0, "Köszönöm."),
            (129.0, 132.0, "Szükségem lenne az irányítószámra, illetve a település nevére."),
            (133.0, 135.0, "9200 Mosonmagyaróvár.")]
    w = find_windows(segs, segs[-1][1] + 5)
    assert len(w) == 1 and w[0][0] < 126.0


def test_felvetel_vege_ujrahallgat():
    segs = [(10.0, 20.0, "Üdvözlöm."), (300.0, 310.0, "Mit szól hozzá, legyen a kettő üveg?")]
    w = find_windows(segs, 400)
    assert w and w[-1][2] == "vég" and w[-1][1] <= 400


def test_rovid_valasz_elfogadva():
    neigh = [Q_RENDELES, "Köszönöm a bizalmát."]
    assert accept_segment("Igen.", 0.1, -0.4, neigh)
    assert accept_segment("Igen, kérem.", 0.1, -0.4, neigh)
    assert accept_segment("Rendben.", 0.1, -0.4, ["Egy utolsó bizalmat adjon nekem, kérem. Rendben?"])
    assert accept_segment("Kovács Jánosné.", 0.2, -0.6, ["Szükségem lenne a teljes nevére.", "Köszönöm."],
                          kind="név", word_prob=0.85)
    assert accept_segment("Hát igen.", 0.2, -0.6, neigh, word_prob=0.7)


def test_robot_ismetles_es_hallucinacio_elutasitva():
    neigh = [Q_RENDELES, "Köszönöm a bizalmát. A rendelés véglegesítéséhez."]
    assert not accept_segment("erősítse meg egy határozott érthető igennel", 0.1, -0.3, neigh)
    assert not accept_segment("Köszönöm a bizalmát.", 0.1, -0.3, neigh)
    assert not accept_segment("Feliratot készítette: valaki", 0.1, -0.3, neigh)
    assert not accept_segment("Igen.", 0.9, -0.3, neigh)      # csend
    assert not accept_segment("Igen.", 0.1, -1.6, neigh)      # nagyon bizonytalan
    assert not accept_segment("Привет", 0.1, -0.3, neigh)     # nem latin betűs zaj
    assert not accept_segment("", 0.1, -0.3, neigh)
    # valódi felvételeken (12-17-i teszt) a felerősített zajból keletkezett szövegek
    for zaj in ("NAMASTE", "Köszönöm, Matt.", "Köszönöm szépen!", "Ben, ben.", "Nél.", "Egan", "Rendben?"):
        assert not accept_segment(zaj, 0.2, -0.5, neigh, word_prob=0.8), zaj
    assert not accept_segment("Egan", 0.2, -0.5, ["Szükségem lenne a teljes nevére."], kind="név", word_prob=0.9)
    assert not accept_segment("Igen.", 0.2, -0.5, neigh, word_prob=0.3)  # bizonytalan szó


def test_beillesztes_idorendben_jelolessel():
    segs = [(100.0, 105.0, Q_RENDELES), (106.0, 110.0, "Köszönöm a bizalmát.")]
    lines = [fmt_line(s, t, r) for s, _e, t, r in merge_lines(segs, [(105.3, 105.8, "Igen.")])]
    assert lines[1] == f"[1:45] Igen. {MARK}"
    assert lines[0].startswith("[1:40]") and lines[2].startswith("[1:46]")


def test_atiras_ujrahallgatassal_hamis_modellel(monkeypatch):
    """A teljes menet hamis Whisper-modellel: az első kör kihagyja az igent, az újrahallgatás visszahozza."""
    import types
    import numpy as np
    import faster_whisper
    from agent.transcribe import Transcriber

    S = types.SimpleNamespace

    class FakeModel:
        def transcribe(self, audio, **kw):
            if isinstance(audio, str):  # első, teljes kör
                segs = [S(start=100.0, end=105.0, text=" " + Q_RENDELES),
                        S(start=106.0, end=110.0, text=" Köszönöm a bizalmát. A rendelés véglegesítéséhez...")]
                return iter(segs), S(duration=120.0)
            assert kw.get("vad_filter") is False
            assert kw.get("word_timestamps") is True
            # a valódi Whisper a robot kérdésének végét és az ügyfél igenjét egy szegmensbe vonja össze
            W = lambda s, e, w: S(start=s, end=e, word=w, probability=0.9)  # noqa: E731
            return [S(start=0.0, end=1.6, text=" érthető igennel. Igen.", no_speech_prob=0.2, avg_logprob=-0.4,
                      words=[W(0.0, 0.3, " érthető"), W(0.3, 0.6, " igennel."), W(1.1, 1.5, " Igen.")])], \
                S(duration=3.0)

    monkeypatch.setattr(faster_whisper, "decode_audio", lambda p, sampling_rate=16000: np.full(16000 * 120, 0.01,
                                                                                                dtype=np.float32))
    tr = Transcriber({"language": "hu"})
    tr._model, tr._device = FakeModel(), "cpu"
    out = tr.transcribe("hivas.m4a")
    lines = out.split("\n")
    assert len(lines) == 3 and lines[1].endswith(f"Igen. {MARK}")
    assert tr.last_relisten == 1

    tr2 = Transcriber({"language": "hu", "relisten": False})
    tr2._model, tr2._device = FakeModel(), "cpu"
    assert MARK not in tr2.transcribe("hivas.m4a")


def test_csak_a_resbe_eso_szavak():
    ws = [(0.0, 0.3, " érthető", 0.9), (0.3, 0.6, " igennel.", 0.9), (1.1, 1.5, " Igen.", 0.8),
          (1.9, 2.4, " Köszönöm", 0.9)]
    st, en, txt, p = words_in_gap(ws, 104.6, 105.0, 106.0, Q_RENDELES, "Köszönöm a bizalmát.")
    assert txt == "Igen." and abs(st - 105.7) < 1e-6 and p == 0.8
    assert words_in_gap(ws[:2], 104.6, 105.0, 106.0, Q_RENDELES) is None

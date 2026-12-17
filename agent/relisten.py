"""Elnyelt rövid válaszok újrahallgatása.

A beszédfelismerő (Whisper + VAD) a halk, rövid ügyfélválaszokat ("Igen.", egy név) gyakran kihagyja: az
átiratban a robot kérdése után rögtön a robot következő mondata jön ("Köszönöm a bizalmát..."). Ilyenkor a
kérdés vége és a következő robotmondat közötti néhány másodpercet újra átírjuk, hangerő-kiegyenlítéssel és
VAD nélkül, és ha az ügyfél válasza előkerül, '(újrahallgatva)' jelöléssel betesszük az átiratba.
Ugyanígy újrahallgatjuk a felvétel végét, ha az átirat jóval a hangfájl vége előtt véget ér.

A logika (melyik részt kell újrahallgatni, mi számít valódi válasznak) itt van, modell nélkül tesztelhető.
"""
import re
import unicodedata

MARK = "(újrahallgatva)"

# A robot kérdései, amelyekre az ügyfélnek válaszolnia kell (rendelési igen, bővítés, átvétel, név, cím).
QUESTION_PATTERNS = [
    r"igennel",                       # "...erősítse meg egy határozott érthető igennel"
    r"rendben\s*\?",                  # "Egy utolsó bizalmat adjon nekem, kérem. Rendben?"
    r"mit sz[oó]l(na)? hozz[aá]",     # "Mit szól hozzá, küldhetem...?" / "legyen a kettő üveg?"
    r"k[uü]ldhetem",
    r"legyen [oö]nnek is",
    r"legyen a (kett|k[eé]t|dupla)",
    r"[aá]t tudja venni",
    r"teljes nev[eé]re",
    r"ir[aá]ny[ií]t[oó]sz[aá]m",
    r"utca\s*h[aá]zsz[aá]m",
    r"emelet\s*ajt[oó]",
    r"meg tudn[aá] ism[eé]telni",
]
_Q = re.compile("|".join(QUESTION_PATTERNS), re.I)

# A robot mondatainak tipikus kezdete: ha a kérdés után rögtön ilyen jön, az ügyfél válasza hiányzik.
ROBOT_STARTS = [
    "köszönöm", "nagyon köszönöm", "nagyon szépen köszönöm", "szükségem lenne", "teljesen megértem",
    "amint említettem", "akkor egy", "akkor kettő", "akkor 2", "a rendelés véglegesítéséhez", "a biztonság kedvéért",
    "nekem még kötelességem", "még egy fontos kérdésem", "így a biztonság kedvéért", "szuper", "a csomagot ma adjuk fel", "minden kérdésére", "egy kollégám",
]

# Csendben/zajban gyakori Whisper-hallucinációk: ezeket soha nem tekintjük ügyfélválasznak.
HALLUCINATIONS = [
    "feliratot készítette", "feliratozta", "köszönöm a figyelmet", "köszönöm, hogy megnézted",
    "iratkozz fel", "amara.org", "nézzétek meg", "sziasztok", "viszonthallásra", "viszont hallásra",
    "namaste",
]

ANSWER_WORDS = {"igen", "nem", "rendben", "jó", "legyen", "persze", "oké", "küldje", "kérem", "kérek", "kérjük",
                "természetesen", "jöhet", "mehet", "kipróbálom", "megpróbálom", "átveszem", "átvesszük",
                "tudom", "tudjuk", "elég", "egyet", "kettőt", "kettő", "egy"}

MIN_WORD_PROB_DECISION = 0.5
MIN_WORD_PROB_DATA = 0.7

MIN_GAP_S = 0.0         # a kérdés vége és a következő robotmondat között ennyi hely már elég a gyanúhoz
PAD_BEFORE_S = 0.4      # ennyivel a kérdés vége előtt kezdjük az újrahallgatást
PAD_AFTER_S = 1.2       # ennyivel a következő mondat kezdete után fejezzük be
MIN_WINDOW_S = 2.5
MAX_WINDOW_S = 15.0
TAIL_MIN_S = 20.0       # ha az átirat ennyivel a hangfájl vége előtt véget ér, a végét is újrahallgatjuk
TAIL_MAX_S = 120.0
MAX_NO_SPEECH = 0.6
MIN_AVG_LOGPROB = -1.0


def _norm(t: str) -> str:
    t = unicodedata.normalize("NFC", (t or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t)).strip()


_NAME_Q = re.compile(r"teljes nev[eé]re", re.I)
_ADDR_Q = re.compile(r"ir[aá]ny[ií]t[oó]sz[aá]m|utca\s*h[aá]zsz[aá]m|emelet\s*ajt[oó]|meg tudn[aá] ism[eé]telni", re.I)


def question_kind(text: str) -> str:
    """'név', 'cím' vagy 'döntés' (rendelési igen, bővítés, átvétel)."""
    if _NAME_Q.search(text or ""):
        return "név"
    if _ADDR_Q.search(text or ""):
        return "cím"
    return "döntés"


def is_question(text: str) -> bool:
    return bool(_Q.search(text or ""))


def starts_like_robot(text: str) -> bool:
    n = _norm(text)
    return any(n.startswith(_norm(r)) for r in ROBOT_STARTS)


def is_robot_line(text: str) -> bool:
    return starts_like_robot(text) or is_question(text)


def find_windows(segments, duration: float):
    """segments: [(start, end, text)] időrendben. Visszaadja az újrahallgatandó részeket:
    [(kezdet, vég, ok, rés_eleje, rés_vége)] - a kivágás kicsit tágabb, a válasz a résben (a kérdés vége és a
    következő robotmondat kezdete között) várható."""
    wins = []
    for i, (s, e, t) in enumerate(segments):
        if not is_question(t):
            continue
        nxt = segments[i + 1] if i + 1 < len(segments) else None
        if nxt is None:
            continue  # a felvétel vége: ezt a végi újrahallgatás kezeli
        if not starts_like_robot(nxt[2]) or nxt[0] - e < MIN_GAP_S:
            continue  # van válasz (nem robotmondat jön), a robot még kérdez, vagy nincs hely válasznak
        a = max(0.0, e - PAD_BEFORE_S)
        b = min(duration or nxt[0] + PAD_AFTER_S, nxt[0] + PAD_AFTER_S)
        if b - a < MIN_WINDOW_S:
            b = min(duration or a + MIN_WINDOW_S, a + MIN_WINDOW_S)
        b = min(b, a + MAX_WINDOW_S)
        if b > a:
            wins.append((a, b, question_kind(t), e, nxt[0]))
    if segments and duration:
        last_end = max(e for _, e, _ in segments)
        if duration - last_end >= TAIL_MIN_S:
            a = max(0.0, last_end - PAD_BEFORE_S)
            wins.append((a, min(duration, a + TAIL_MAX_S), "vég", last_end, duration))
    # átfedő részek összevonása
    wins.sort()
    merged = []
    for w in wins:
        if merged and w[0] <= merged[-1][1]:
            p = merged[-1]
            merged[-1] = (p[0], max(p[1], w[1]), p[2] if p[2] == w[2] else "döntés", min(p[3], w[3]), max(p[4], w[4]))
        else:
            merged.append(w)
    return merged


def _words(t: str):
    return [w for w in _norm(t).split() if w]


def accept_segment(text: str, no_speech_prob: float, avg_logprob: float, neighbour_texts,
                   kind: str = "döntés", word_prob: float = 1.0) -> bool:
    """Valódi, új ügyfélszöveg-e az újrahallgatott rész (nem csend, nem hallucináció, nem a robot ismételve).
    A felerősített zajból a Whisper gyakran kitalál valamit ("NAMASTE", "Köszönöm szépen!", "Ben, ben."),
    ezért szigorú: döntésnél (és a felvétel végén) csak tipikus válaszszóval, névnél/címnél csak magabiztos
    felismeréssel fogadja el."""
    n = _norm(text)
    if not n or len(n) < 2:
        return False
    if no_speech_prob is not None and no_speech_prob > MAX_NO_SPEECH:
        return False
    if avg_logprob is not None and avg_logprob < MIN_AVG_LOGPROB:
        return False
    if any(_norm(h) in n for h in HALLUCINATIONS):
        return False
    if re.search(r"[^\u0000-\u024f\s]", text or ""):
        return False  # nem latin betűs (cirill, kínai...) - zajból keletkezett
    if (text or "").strip().endswith("?"):
        return False  # kérdés: jellemzően a robot saját mondata ("Rendben?")
    ws = _words(text)
    known = set()
    for t in neighbour_texts:
        known.update(_words(t))
    overlap = sum(w in known for w in ws) / len(ws) if ws else 1.0
    if len(ws) > 2 and overlap >= 0.6:
        return False  # a robot már leírt mondatának (része) újra
    if is_robot_line(text) and len(ws) > 3:
        return False  # a robot egy másik mondata
    if kind in ("név", "cím"):
        return word_prob >= MIN_WORD_PROB_DATA and (len(ws) >= 2 or bool(re.search(r"\d", text)))
    # döntés / felvétel vége: legyen benne valódi válaszszó, és elég magabiztos legyen a felismerés
    return word_prob >= MIN_WORD_PROB_DECISION and any(w in ANSWER_WORDS for w in ws)


def _overlap(a: str, b: str) -> float:
    wa, wb = _words(a), set(_words(b))
    return sum(w in wb for w in wa) / len(wa) if wa else 0.0


def recover_from_second_pass(segs, segs2, windows, max_shift: float = 6.0):
    """segs: az első (tippes) átirat, segs2: a második (tipp nélküli) átirat, [(start, end, text)].
    windows: find_windows eredménye. Minden hiányzó válaszhelynél megkeresi a második átiratban ugyanazt a
    robotkérdést, és az utána következő, nem robottól származó sorokat (a robot következő mondatáig) visszaadja,
    ha valódi válasznak tűnnek."""
    found = []
    for a, _b, kind, g0, g1 in windows:
        if kind == "vég":
            continue
        q = next((x for x in reversed(segs) if abs(x[1] - g0) < 0.01), None)
        nxt = next((x for x in segs if abs(x[0] - g1) < 0.01), None)
        if not q or not nxt:
            continue
        # ugyanaz a kérdés a második átiratban (időben közel, szövegben hasonló)
        cands = [(i, _overlap(q[2], x[2])) for i, x in enumerate(segs2) if abs(x[0] - q[0]) <= max_shift]
        cands = [c for c in cands if c[1] >= 0.5]
        if not cands:
            continue
        i = max(cands, key=lambda c: c[1])[0]
        for x in segs2[i + 1:i + 4]:
            if starts_like_robot(x[2]) or is_question(x[2]) or _overlap(x[2], nxt[2]) >= 0.5:
                break
            if x[0] > g1 + max_shift:
                break
            if accept_segment(x[2], None, None, [q[2], nxt[2]], kind=kind) and \
                    not any(abs(x[0] - f[0]) < 0.5 for f in found):
                found.append(x)
    return found


def merge_lines(segments, extra):
    """segments, extra: [(start, end, text)]; az extra sorokat jelöléssel, időrendben beilleszti."""
    out = [(s, e, t, False) for s, e, t in segments] + [(s, e, t, True) for s, e, t in extra]
    out.sort(key=lambda x: (x[0], x[3]))
    return out


def fmt_line(start: float, text: str, recovered: bool, ts: bool = True) -> str:
    t = text.strip() + (f" {MARK}" if recovered else "")
    return f"[{int(start // 60)}:{int(start % 60):02d}] {t}" if ts else t

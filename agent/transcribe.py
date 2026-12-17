"""Beszéd -> szöveg. Alapból helyi faster-whisper (az adat nem hagyja el a gépet)."""
import logging
import os
import re

from .relisten import find_windows, fmt_line, merge_lines, recover_from_second_pass

log = logging.getLogger(__name__)


class Transcriber:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.provider = cfg.get("provider", "local")
        self._model = None
        self._device = None
        self.last_duration = None
        self.last_relisten = 0  # az utolsó hívásban újrahallgatással visszanyert sorok száma
        self.on_progress = None  # fn(arány 0..1, hang hossza mp) - a kezelőfelület folyamatjelzőjéhez

    @staticmethod
    def _add_cuda_dll_dirs():
        """Windows: a CUDA könyvtárak (cuBLAS, cuDNN) a program mappájában vagy a 'cuda' almappában lehetnek."""
        import sys
        base = os.path.dirname(sys.executable if getattr(sys, "frozen", False) else os.path.abspath(__file__))
        for d in (base, os.path.join(base, "cuda"), os.path.join(os.path.dirname(base), "cuda")):
            if os.path.isdir(d):
                os.environ["PATH"] = d + os.pathsep + os.environ.get("PATH", "")
                if hasattr(os, "add_dll_directory"):
                    try:
                        os.add_dll_directory(d)
                    except OSError:
                        pass

    def _resolve_device(self):
        device = str(self.cfg.get("device", "auto")).lower()
        ctype = str(self.cfg.get("compute_type", "auto")).lower()
        if device in ("auto", "cuda"):
            self._add_cuda_dll_dirs()
            try:
                import ctranslate2
                n = ctranslate2.get_cuda_device_count()
            except Exception as e:  # noqa: BLE001
                log.warning("CUDA ellenőrzés hiba: %s", e)
                n = 0
            if n > 0:
                device = "cuda"
            else:
                if device == "cuda":
                    log.warning("Nincs használható NVIDIA kártya / CUDA - CPU-n fut tovább.")
                device = "cpu"
        if ctype == "auto":
            ctype = "float16" if device == "cuda" else "int8"
        return device, ctype

    def _load(self, device, ctype):
        from faster_whisper import WhisperModel
        log.info("Whisper modell betöltése: %s (%s/%s) - első alkalommal letölti, ez eltarthat egy ideig",
                 self.cfg.get("local_model"), device, ctype)
        self._model = WhisperModel(self.cfg.get("local_model", "large-v3-turbo"), device=device, compute_type=ctype)
        self._device = device

    def _local_model(self):
        if self._model is None:
            device, ctype = self._resolve_device()
            try:
                self._load(device, ctype)
            except Exception as e:  # noqa: BLE001
                if device != "cuda":
                    raise
                log.warning("GPU-s betöltés sikertelen (%s) - CPU-ra váltok.", e)
                self._load("cpu", "int8")
        return self._model

    # A beszédfelismerőnek adott "előzmény" szöveg: a gyakori szavakat (terméknevek, címrészek)
    # ezzel pontosabban írja le. A config transcription.initial_prompt felülírja.
    # A beszédfelismerőnek adott "előzmény" szöveg: a hívásokban rendszeresen elhangzó szavak és mondatok
    # (cégnév, termékek, az operátor állandó mondatai). Ezeket így helyesen írja le. config: transcription.initial_prompt
    # FONTOS: rövid maradjon (kb. 100 token)! A Whisper egy 30 mp-es ablakba az előzménnyel együtt kb. 448
    # tokent tud; a hosszú előzmény (tesztben 220+ token) miatt az ablakok végéről szöveg maradt ki.
    DEFAULT_PROMPT = (
        "Természetvarázs. Fűzfa spray, Kollagén zselé, Gránátalma spray. Gyulladás, fájdalomcsillapító. "
        "Díjtalan házhozszállítás, pénzvisszafizetési garancia. Irányítószám, utca, házszám.")
    MAX_HINT_CHARS = 60

    def _prompt(self, hint: str = "") -> str:
        base = self.cfg.get("initial_prompt", self.DEFAULT_PROMPT) or ""
        m = re.search(r"vonalon\s*-\s*([^-]+?)\s*-", hint or "", re.I)
        if m and not all(p.strip().lower() in base.lower() for p in m.group(1).split("+")):
            base += f" Termék: {m.group(1).strip()}."
        return base.strip()

    def _hotwords(self, email_text: str = "") -> str:
        """Hívásonkénti kulcsszavak a VCC levélből: ügyfél neve, település (irányítószámból), utca.
        Az operátor gépelése hibás lehet, de a helyes írásmódhoz közel áll - a felismerő ebből tájékozódik."""
        if not email_text or not self.cfg.get("use_email_hints", True):
            return ""
        words = []
        m = re.search(r"N[eé]v[ \t]*:[ \t]*([^\n]{2,60})", email_text, re.I)
        if m and not re.search(r"\w+\s*:", m.group(1)):
            words.append(m.group(1).strip())
        m = re.search(r"C[ií]m[ \t]*:[ \t]*([^\n]{2,120})", email_text, re.I)
        if m:
            cim = m.group(1).strip()
            towns = []
            z = re.search(r"\b(\d{4})\b", cim)
            if z:
                try:
                    from .validate import towns_for_zip
                    towns = towns_for_zip(z.group(1))[:3]
                    words += towns
                except Exception:  # noqa: BLE001
                    pass
            street = re.sub(r"\b\d{4}\b", "", cim)
            for w in towns:
                street = street.replace(w, " ")
            street = re.sub(r"\s+", " ", re.sub(r"[\d/.,-]+", " ", street)).strip()
            if 2 < len(street) <= 60:
                words.append(street)
        return ", ".join(dict.fromkeys(w for w in words if w))

    def transcribe(self, path, hint: str = "", email_text: str = "") -> str:
        lang = self.cfg.get("language", "hu")
        if self.provider == "openai":
            from openai import OpenAI  # pip install openai; OPENAI_API_KEY környezeti változó kell
            client = OpenAI()
            with open(path, "rb") as f:
                res = client.audio.transcriptions.create(
                    model=self.cfg.get("openai_model", "whisper-1"), file=f, language=lang)
            return res.text.strip()
        try:
            text, info = self._run_local(path, lang, hint, email_text)
        except Exception as e:  # noqa: BLE001
            # Hiányzó cuBLAS/cuDNN DLL csak az első átíráskor derül ki -> CPU-ra váltás, újrapróbálás
            if self._device != "cuda":
                raise
            log.warning("GPU-s átírás hiba (%s) - CPU-ra váltok.", e)
            self._load("cpu", "int8")
            text, info = self._run_local(path, lang, hint, email_text)
        self.last_duration = info.duration
        log.info("Átirat kész (%s): %.0f mp hang, %d karakter", self._device, info.duration, len(text))
        return text

    def _run_local(self, path, lang, hint, email_text=""):
        # A levélből vett nevet/települést az előzmény szöveg végére írjuk (a külön 'hotwords' a hosszú
        # előzménnyel együtt szövegkieséseket okozott a tesztben).
        prompt = self._prompt(hint)
        hot = self._hotwords(email_text)[:self.MAX_HINT_CHARS]
        if hot:
            log.info("Kulcsszavak a levélből: %s", hot)
            prompt = f"{prompt} Ügyfél: {hot}."
        segs, info = self._pass(path, lang, prompt, progress=True)
        ts = self.cfg.get("timestamps", True)
        extra = []
        if self.cfg.get("relisten", True):
            try:
                extra = self._relisten(path, segs, info.duration, lang, self._prompt("") if hot else None)
            except Exception as e:  # noqa: BLE001 - az újrahallgatás hibája ne akassza meg a feldolgozást
                log.warning("Újrahallgatás hiba: %s", e)
        self.last_relisten = len(extra)
        lines = [fmt_line(st, t, rec, ts) for st, _e, t, rec in merge_lines(segs, extra)]
        return "\n".join(lines), info

    def _pass(self, path, lang, prompt, progress=False):
        # Telefonhang: az ügyfél gyakran halkabb, mint a robot/operátor. Az alapértelmezett VAD (0,5) ilyenkor
        # ügyfél-válaszokat vághat ki, ezért érzékenyebb beállítás; condition_on_previous_text=False, hogy egy
        # félrehallás ne vigye tovább/ne nyelje el a következő mondatokat.
        vad = {"threshold": self.cfg.get("vad_threshold", 0.25),
               "min_silence_duration_ms": self.cfg.get("vad_min_silence_ms", 1000),
               "speech_pad_ms": self.cfg.get("vad_speech_pad_ms", 600)}
        segments, info = self._local_model().transcribe(
            str(path), language=lang, vad_filter=self.cfg.get("vad_filter", True), vad_parameters=vad,
            beam_size=5, initial_prompt=prompt or None,
            condition_on_previous_text=self.cfg.get("condition_on_previous_text", False))
        segs = []
        for s in segments:  # a szegmensek menet közben készülnek el -> haladás jelzése
            segs.append((s.start, s.end, s.text.strip()))
            if progress and self.on_progress and info.duration:
                try:
                    self.on_progress(s.end / info.duration, info.duration)
                except Exception:  # noqa: BLE001
                    pass
        return segs, info

    def _relisten(self, path, segs, duration, lang, second_prompt):
        """Elnyelt rövid válaszok (igen, név, cím): ha a robot kérdése után rögtön a robot következő mondata jön,
        a hívást még egyszer átírja a levélből vett név/cím tipp nélkül (a 12-17-i teszten a tipp nélküli átírás
        sok ilyen választ megtalált), és a két átirat összevetésével a hiányzó ügyfélsorokat beteszi."""
        wins = [w for w in find_windows(segs, duration) if w[2] != "vég"]
        if not wins:
            return []
        segs2, _ = self._pass(path, lang, second_prompt)
        found = recover_from_second_pass(segs, segs2, wins)
        log.info("Újrahallgatás: %d hiányzó válaszhely, visszanyerve: %s", len(wins),
                 "; ".join(f"[{int(st // 60)}:{int(st % 60):02d}] {t}" for st, _e, t in found) or "-")
        return found

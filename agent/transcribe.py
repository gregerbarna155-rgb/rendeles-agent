"""Beszéd -> szöveg. Alapból helyi faster-whisper (az adat nem hagyja el a gépet)."""
import logging
import os
import re

log = logging.getLogger(__name__)


class Transcriber:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.provider = cfg.get("provider", "local")
        self._model = None
        self._device = None
        self.last_duration = None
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
    DEFAULT_PROMPT = ("Telefonos rendelés. Termékek: Fűzfa spray, Kollagén zselé, Gránátalma spray. "
                      "Irányítószám, település, utca, házszám, emelet, ajtó. Darab, forint, utánvét, futár.")

    def _prompt(self, hint: str = "") -> str:
        base = self.cfg.get("initial_prompt", self.DEFAULT_PROMPT) or ""
        m = re.search(r"vonalon\s*-\s*([^-]+?)\s*-", hint or "", re.I)
        if m and m.group(1).strip().lower() not in base.lower():
            base += f" Termék: {m.group(1).strip()}."
        return base.strip()

    def transcribe(self, path, hint: str = "") -> str:
        lang = self.cfg.get("language", "hu")
        if self.provider == "openai":
            from openai import OpenAI  # pip install openai; OPENAI_API_KEY környezeti változó kell
            client = OpenAI()
            with open(path, "rb") as f:
                res = client.audio.transcriptions.create(
                    model=self.cfg.get("openai_model", "whisper-1"), file=f, language=lang)
            return res.text.strip()
        try:
            text, info = self._run_local(path, lang, hint)
        except Exception as e:  # noqa: BLE001
            # Hiányzó cuBLAS/cuDNN DLL csak az első átíráskor derül ki -> CPU-ra váltás, újrapróbálás
            if self._device != "cuda":
                raise
            log.warning("GPU-s átírás hiba (%s) - CPU-ra váltok.", e)
            self._load("cpu", "int8")
            text, info = self._run_local(path, lang, hint)
        self.last_duration = info.duration
        log.info("Átirat kész (%s): %.0f mp hang, %d karakter", self._device, info.duration, len(text))
        return text

    def _run_local(self, path, lang, hint):
        segments, info = self._local_model().transcribe(
            str(path), language=lang, vad_filter=True, beam_size=5,
            initial_prompt=self._prompt(hint) or None)
        ts = self.cfg.get("timestamps", True)
        lines = []
        for s in segments:  # a szegmensek menet közben készülnek el -> haladás jelzése
            lines.append(f"[{int(s.start // 60)}:{int(s.start % 60):02d}] {s.text.strip()}" if ts else s.text.strip())
            if self.on_progress and info.duration:
                try:
                    self.on_progress(s.end / info.duration, info.duration)
                except Exception:  # noqa: BLE001
                    pass
        return "\n".join(lines), info

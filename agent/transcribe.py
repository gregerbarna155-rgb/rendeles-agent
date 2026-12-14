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

    def _local_model(self):
        if self._model is None:
            from faster_whisper import WhisperModel
            log.info("Whisper modell betöltése: %s (%s/%s) - első alkalommal letölti, ez eltarthat egy ideig",
                     self.cfg.get("local_model"), self.cfg.get("device"), self.cfg.get("compute_type"))
            self._model = WhisperModel(self.cfg.get("local_model", "large-v3"),
                                       device=self.cfg.get("device", "cpu"),
                                       compute_type=self.cfg.get("compute_type", "int8"))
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
        segments, info = self._local_model().transcribe(
            str(path), language=lang, vad_filter=True, beam_size=5,
            initial_prompt=self._prompt(hint) or None)
        text = "\n".join(s.text.strip() for s in segments)
        log.info("Átirat kész: %.0f mp hang, %d karakter", info.duration, len(text))
        return text

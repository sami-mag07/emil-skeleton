"""Speech-to-Text mit faster-whisper (lokal, kostenlos).

Das Modell wird beim ersten Aufruf geladen (Download beim allerersten Mal,
'small' ~460 MB) und danach im Prozess gecacht.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path

logger = logging.getLogger(__name__)

_model = None
_model_lock = threading.Lock()
_model_name: str | None = None


def _get_model(model_name: str):
    global _model, _model_name
    with _model_lock:
        if _model is None or _model_name != model_name:
            from faster_whisper import WhisperModel

            logger.info("Lade Whisper-Modell '%s' (erster Aufruf kann dauern)...", model_name)
            _model = WhisperModel(model_name, device="cpu", compute_type="int8")
            _model_name = model_name
            logger.info("Whisper-Modell '%s' geladen.", model_name)
    return _model


def transcribe(audio_path: Path, model_name: str = "small", language: str = "de") -> str:
    """Transkribiert eine Audiodatei (z.B. Telegram-.oga) zu Text. Blockierend –
    im Bot über asyncio.to_thread() aufrufen."""
    model = _get_model(model_name)
    segments, info = model.transcribe(str(audio_path), language=language, vad_filter=True)
    text = " ".join(segment.text.strip() for segment in segments).strip()
    logger.info(
        "Transkribiert (%.1fs Audio, Sprache=%s): %s",
        info.duration, info.language, text[:120],
    )
    return text

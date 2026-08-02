"""Text-to-Speech: ElevenLabs (wenn ELEVENLABS_API_KEY gesetzt), sonst edge-tts.

Audio-Antworten werden NUR verschickt, wenn der Nutzer ausdrücklich danach fragt –
der Orchestrator markiert das, indem er seine Antwort mit [[AUDIO]] beginnt
(siehe split_audio_marker()).
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import aiohttp
import edge_tts

logger = logging.getLogger(__name__)

AUDIO_MARKER = "[[AUDIO]]"

_ELEVENLABS_URL = "https://api.elevenlabs.io/v1/text-to-speech/{voice_id}?output_format=mp3_44100_128"


def split_audio_marker(reply: str) -> tuple[bool, str]:
    """Prüft, ob der Orchestrator eine Audio-Antwort angefordert hat.

    -> (audio_gewuenscht, Text ohne Marker). Der Marker wird auch entfernt,
    wenn das Modell ihn mitten in den Text gesetzt hat.
    """
    wants_audio = AUDIO_MARKER in reply
    text = reply.replace(AUDIO_MARKER, "").strip()
    return wants_audio, text


def plain_for_speech(text: str, max_chars: int = 700) -> str:
    """Antworttext fürs Vorlesen säubern: Markdown, Links und Emojis raus."""
    text = re.sub(r"https?://\S+", "", text)                 # Links
    text = re.sub(r"[*_`#>~\[\]()|]", " ", text)             # Markdown-Zeichen
    text = re.sub(r"[\U0001F000-\U0001FAFF☀-➿️]", "", text)  # Emojis
    text = re.sub(r"\s+", " ", text).strip()
    if len(text) > max_chars:
        text = text[:max_chars].rsplit(" ", 1)[0] + " … Den Rest liest du in der Textnachricht."
    return text


async def _synthesize_elevenlabs(text: str, out_path: Path, config) -> Path:
    url = _ELEVENLABS_URL.format(voice_id=config.elevenlabs_voice_id)
    payload = {"text": text, "model_id": config.elevenlabs_model}
    headers = {"xi-api-key": config.elevenlabs_api_key}
    timeout = aiohttp.ClientTimeout(total=60)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(url, json=payload, headers=headers) as resp:
            resp.raise_for_status()
            out_path.write_bytes(await resp.read())
    logger.debug("ElevenLabs-TTS erzeugt: %s (%d Zeichen)", out_path, len(text))
    return out_path


async def synthesize(text: str, out_path: Path, voice: str = "de-DE-KatjaNeural",
                     config=None) -> Path:
    """Erzeugt eine MP3-Datei aus Text.

    Mit konfiguriertem ElevenLabs-Key wird ElevenLabs genutzt; schlägt das fehl
    (ungültiger Key, Quota, Netz), fällt es leise auf edge-tts zurück, damit
    die Audio-Antwort nie ganz ausfällt.
    """
    if config is not None and getattr(config, "elevenlabs_api_key", ""):
        try:
            return await _synthesize_elevenlabs(text, out_path, config)
        except Exception:
            logger.exception("ElevenLabs-TTS fehlgeschlagen – Fallback auf edge-tts")

    communicate = edge_tts.Communicate(text, voice=voice)
    await communicate.save(str(out_path))
    logger.debug("edge-tts erzeugt: %s (%d Zeichen)", out_path, len(text))
    return out_path

"""Zentrale Konfiguration – lädt alle Werte aus der .env."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from dotenv import load_dotenv



# Standardmodelle, die EINZIGE Stelle mit Modellnamen im Code.
# ORCHESTRATOR_MODEL / AGENT_MODEL in der .env überschreiben sie.
DEFAULT_MODELS = {"orchestrator": "gpt-5.4-mini", "agent": "gpt-5.5"}

class ConfigError(Exception):
    """Fehlende oder ungültige Konfiguration."""


def _parse_bool(value: str) -> bool:
    return value.strip().lower() in ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Config:
    # Telegram
    telegram_bot_token: str
    allowed_user_id: int

    # OpenAI
    openai_api_key: str
    orchestrator_model: str
    agent_model: str
    mock_llm: bool

    # Speech
    whisper_model: str
    whisper_language: str
    tts_voice: str

    # Speicher / Logging
    db_path: Path
    log_level: str
    log_file: Path

    # Briefing / Zeit
    briefing_hour: int
    timezone: str

    # Integrationen (optional, degradieren freundlich wenn leer)
    obsidian_vault_path: Path | None
    caldav_url: str
    caldav_username: str
    caldav_app_password: str
    caldav_calendar_name: str
    gmail_address: str
    gmail_app_password: str
    webde_address: str
    webde_app_password: str

    # WhatsApp-Kanal über OpenWA (optional; leer = Kanal aus)
    openwa_base_url: str
    openwa_api_key: str
    whatsapp_session: str
    whatsapp_allowed_number: str
    openwa_webhook_port: int
    openwa_webhook_secret: str
    # Host, unter dem das Gateway den Webhook erreicht (Docker: host.docker.internal),
    # und Adresse, auf der der Webhook-Server lauscht
    openwa_webhook_host: str
    openwa_webhook_bind: str

    # Wem gehört der Assistent? Der Name steht in Prompts und Begrüßungen,
    # der Absendername unter gesendeten Mails. Leer = der Agent bleibt neutral
    # und spricht seinen Nutzer ohne Namen an.
    owner_name: str = ""
    email_sender_name: str = ""

    # Luma: Session-Cookie aus dem eingeloggten Browser (optional).
    # Nur damit kann der Agent den Nutzer zu einem Event anmelden,
    # sonst schickt er den Link.
    luma_session_cookie: str = ""

    # ElevenLabs-TTS (optional; leer = edge-tts)
    elevenlabs_api_key: str = ""
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    elevenlabs_model: str = "eleven_multilingual_v2"


def load_config(env_file: str | Path | None = None) -> Config:
    """Lädt die Konfiguration aus .env (oder einer angegebenen Datei)."""
    load_dotenv(env_file, override=False)

    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    if not token or token.startswith("123456789:AAExample"):
        raise ConfigError(
            "TELEGRAM_BOT_TOKEN fehlt. Kopiere .env.example nach .env und trage "
            "das Token von @BotFather ein (siehe README)."
        )

    user_id_raw = os.getenv("TELEGRAM_ALLOWED_USER_ID", "").strip()
    try:
        allowed_user_id = int(user_id_raw)
    except ValueError:
        raise ConfigError(
            "TELEGRAM_ALLOWED_USER_ID fehlt oder ist keine Zahl. "
            "Deine ID bekommst du z.B. von @userinfobot auf Telegram."
        ) from None

    vault_raw = os.getenv("OBSIDIAN_VAULT_PATH", "").strip()

    owner_name = os.getenv("OWNER_NAME", "").strip()

    return Config(
        owner_name=owner_name,
        email_sender_name=os.getenv("EMAIL_SENDER_NAME", owner_name).strip(),
        telegram_bot_token=token,
        allowed_user_id=allowed_user_id,
        openai_api_key=os.getenv("OPENAI_API_KEY", "").strip(),
        orchestrator_model=(os.getenv("ORCHESTRATOR_MODEL") or DEFAULT_MODELS["orchestrator"]).strip(),
        agent_model=(os.getenv("AGENT_MODEL") or DEFAULT_MODELS["agent"]).strip(),
        mock_llm=_parse_bool(os.getenv("MOCK_LLM", "false")),
        whisper_model=os.getenv("WHISPER_MODEL", "small").strip(),
        whisper_language=os.getenv("WHISPER_LANGUAGE", "de").strip(),
        tts_voice=os.getenv("TTS_VOICE", "de-DE-KatjaNeural").strip(),
        db_path=Path(os.getenv("DB_PATH", "data/assistant.db")),
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper(),
        log_file=Path(os.getenv("LOG_FILE", "data/agent.log")),
        briefing_hour=int(os.getenv("BRIEFING_HOUR", "8")),
        timezone=os.getenv("TIMEZONE", "Europe/Berlin").strip(),
        obsidian_vault_path=Path(vault_raw) if vault_raw else None,
        caldav_url=os.getenv("CALDAV_URL", "https://caldav.icloud.com").strip(),
        caldav_username=os.getenv("CALDAV_USERNAME", "").strip(),
        caldav_app_password=os.getenv("CALDAV_APP_PASSWORD", "").strip(),
        caldav_calendar_name=os.getenv("CALDAV_CALENDAR_NAME", "").strip(),
        gmail_address=os.getenv("GMAIL_ADDRESS", "").strip(),
        gmail_app_password=os.getenv("GMAIL_APP_PASSWORD", "").strip(),
        webde_address=os.getenv("WEBDE_ADDRESS", "").strip(),
        webde_app_password=os.getenv("WEBDE_APP_PASSWORD", "").strip(),
        openwa_base_url=os.getenv("OPENWA_BASE_URL", "").strip().rstrip("/"),
        openwa_api_key=os.getenv("OPENWA_API_KEY", "").strip(),
        whatsapp_session=os.getenv("WHATSAPP_SESSION", "").strip(),
        whatsapp_allowed_number=os.getenv("WHATSAPP_ALLOWED_NUMBER", "").strip(),
        openwa_webhook_port=int(os.getenv("OPENWA_WEBHOOK_PORT", "8391")),
        openwa_webhook_secret=os.getenv("OPENWA_WEBHOOK_SECRET", "").strip(),
        openwa_webhook_host=os.getenv("OPENWA_WEBHOOK_HOST", "127.0.0.1").strip(),
        openwa_webhook_bind=os.getenv("OPENWA_WEBHOOK_BIND", "127.0.0.1").strip(),
        luma_session_cookie=os.getenv("LUMA_SESSION_COOKIE", "").strip(),
        elevenlabs_api_key=os.getenv("ELEVENLABS_API_KEY", "").strip(),
        elevenlabs_voice_id=os.getenv("ELEVENLABS_VOICE_ID", "21m00Tcm4TlvDq8ikWAM").strip(),
        elevenlabs_model=os.getenv("ELEVENLABS_MODEL", "eleven_multilingual_v2").strip(),
    )

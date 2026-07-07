"""Einstiegspunkt: Konfiguration laden, Logging aufsetzen, Bot starten (Long Polling)."""

import logging
import sys

from core.config import ConfigError, load_config
from core.logging_setup import setup_logging


def main() -> None:
    try:
        config = load_config()
    except ConfigError as e:
        print(f"❌ Konfigurationsfehler: {e}", file=sys.stderr)
        sys.exit(1)

    setup_logging(config)
    logger = logging.getLogger("main")

    from bot.telegram_bot import build_application

    app = build_application(config)
    logger.info(
        "Bot startet (Long Polling). Erlaubte User-ID: %s | Mock-LLM: %s",
        config.allowed_user_id, config.mock_llm,
    )
    app.run_polling(allowed_updates=["message"])


if __name__ == "__main__":
    main()

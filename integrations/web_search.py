"""Websuche über die eingebaute OpenAI-Websuche (Responses API).

Liefert eine Antwort mit Quellen-Links. Blockierend – über asyncio.to_thread().
"""

from __future__ import annotations

import logging

from core.config import Config
from core.llm import get_client

logger = logging.getLogger(__name__)

_INSTRUCTIONS = (
    "Du bist ein Recherche-Assistent. Beantworte die Frage aktuell und präzise "
    "auf Deutsch. Nenne am Ende die wichtigsten Quellen als Links (max. 5). "
    "Antworte kompakt, die Antwort wird per Telegram gelesen."
)


def search(config: Config, query: str) -> str:
    if config.mock_llm:
        return f"[Mock] Websuche zu: {query}"

    client = get_client(config)
    last_error: Exception | None = None
    # Tool-Name variiert je nach API-Version – beide probieren.
    for tool_type in ("web_search", "web_search_preview"):
        try:
            response = client.responses.create(
                model=config.agent_model,
                tools=[{"type": tool_type}],
                instructions=_INSTRUCTIONS,
                input=query,
            )
            return response.output_text.strip()
        except Exception as e:
            last_error = e
            logger.warning("Websuche mit tool '%s' fehlgeschlagen: %s", tool_type, e)
    raise RuntimeError(f"Websuche fehlgeschlagen: {last_error}")

"""Research-Agent: Exa-Suche + Webseiten-Lesen im Tool-Loop.

Sucht erst (exa_search), liest bei Bedarf einzelne Treffer oder vom Nutzer
geschickte URLs nach (read_page). Fällt bei Fehlern auf die eingebaute
OpenAI-Websuche zurück, damit Recherche nie komplett ausfällt.
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from core import settings as runtime_settings
from core.config import Config
from core.llm import run_tool_loop, tool
from integrations import reach, web_search

logger = logging.getLogger(__name__)

_SYSTEM = """Du bist der Recherche-Agent deines Nutzers. Aktuelle Zeit: {now} ({tz}).

Arbeitsweise:
- exa_search findet aktuelle Quellen im ganzen Netz (semantische Suche).
- read_page liest eine konkrete Webseite als Text. Nutze es, wenn Suchtreffer
  nicht genug Details liefern oder wenn in der Aufgabe eine URL steht.
- Typischer Ablauf: erst suchen, dann die 1-2 vielversprechendsten Treffer lesen.

Antworte kompakt auf Deutsch, die Antwort wird auf WhatsApp gelesen.
Nenne am Ende die wichtigsten Quellen als Links (max. 3)."""

_TOOLS = [
    tool("exa_search", "Websuche: findet aktuelle Seiten und Artikel zum Thema.",
         {"query": {"type": "string", "description": "Suchanfrage"},
          "num_results": {"type": "integer", "description": "Anzahl Treffer, 1-10 (Standard 5)"}},
         required=["query"]),
    tool("read_page", "Eine Webseite als Text lesen (Artikel, Event-Seite, Doku).",
         {"url": {"type": "string", "description": "Vollständige URL"}},
         required=["url"]),
]

_HANDLERS = {
    "exa_search": lambda query, num_results=5: reach.exa_search(query, num_results),
    "read_page": lambda url: reach.read_page(url),
}


def run(config: Config, task: str) -> str:
    now = datetime.now(ZoneInfo(config.timezone))
    system = _SYSTEM.format(now=now.strftime("%A, %d.%m.%Y %H:%M"), tz=config.timezone)
    try:
        return run_tool_loop(
            config, runtime_settings.agent_model(config), system,
            [{"role": "user", "content": task}], _TOOLS, _HANDLERS,
        )
    except Exception:
        logger.exception("Research-Tool-Loop fehlgeschlagen — Fallback OpenAI-Websuche")
        return web_search.search(config, task)

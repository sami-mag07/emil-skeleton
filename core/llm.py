"""OpenAI-Zugriff: Client, Tool-Loop für Agents, Mock-Modus.

Alle Funktionen sind blockierend (synchron) – im Bot werden sie über
asyncio.to_thread() aufgerufen, damit der Event-Loop frei bleibt.
"""

from __future__ import annotations

import json
import logging
from typing import Callable

from core.config import Config

logger = logging.getLogger(__name__)

_client = None
_client_key: str | None = None


def get_client(config: Config):
    """OpenAI-Client, pro Prozess gecacht."""
    global _client, _client_key
    if _client is None or _client_key != config.openai_api_key:
        from openai import OpenAI

        _client = OpenAI(api_key=config.openai_api_key)
        _client_key = config.openai_api_key
    return _client


def run_tool_loop(
    config: Config,
    model: str,
    system: str,
    messages: list[dict],
    tools: list[dict] | None = None,
    handlers: dict[str, Callable[..., str]] | None = None,
    max_rounds: int = 8,
) -> str:
    """Chat-Completion mit Function-Calling-Schleife.

    `handlers` bildet Tool-Namen auf Python-Funktionen ab; deren Rückgabe
    (String) geht als Tool-Ergebnis zurück ans Modell, bis es final antwortet.
    """
    if config.mock_llm:
        return f"[Mock] Antwort von {model} auf: {messages[-1]['content'][:80]}"

    client = get_client(config)
    convo = [{"role": "system", "content": system}, *messages]

    for _ in range(max_rounds):
        response = client.chat.completions.create(
            model=model,
            messages=convo,
            tools=tools or None,
        )
        msg = response.choices[0].message

        if not msg.tool_calls:
            return (msg.content or "").strip()

        convo.append(
            {
                "role": "assistant",
                "content": msg.content,
                "tool_calls": [tc.model_dump() for tc in msg.tool_calls],
            }
        )
        for tc in msg.tool_calls:
            name = tc.function.name
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {}
            logger.info("Tool-Aufruf: %s(%s)", name, tc.function.arguments)
            handler = (handlers or {}).get(name)
            if handler is None:
                result = f"Fehler: unbekanntes Tool '{name}'"
            else:
                try:
                    result = handler(**args)
                except Exception as e:  # Tool-Fehler gehen als Text zurück ans Modell
                    logger.exception("Tool '%s' fehlgeschlagen", name)
                    result = f"Fehler in {name}: {e}"
            convo.append({"role": "tool", "tool_call_id": tc.id, "content": str(result)[:8000]})

    return "⚠️ Ich habe zu viele Arbeitsschritte gebraucht und breche hier ab. Formuliere die Aufgabe bitte kleiner."


def tool(name: str, description: str, params: dict, required: list[str] | None = None) -> dict:
    """Kurzschreibweise für ein OpenAI-Function-Tool-Schema."""
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": params,
                "required": required or [],
            },
        },
    }

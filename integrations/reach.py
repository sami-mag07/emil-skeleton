"""Recherche-Werkzeuge ohne API-Key: Jina Reader + Exa-Suche.

- read_page(): liest eine beliebige Webseite als sauberen Text (r.jina.ai).
- exa_search(): semantische Websuche über den kostenlosen Exa-MCP-Endpoint
  (JSON-RPC über HTTP, Antwort kommt als JSON oder SSE-Stream).

Beides blockierend — läuft im Tool-Loop des Research-Agents (eigener Thread).
"""

from __future__ import annotations

import json
import logging

import httpx

logger = logging.getLogger(__name__)

JINA_READER = "https://r.jina.ai/"
EXA_MCP_URL = "https://mcp.exa.ai/mcp"
_TIMEOUT = 40.0
MAX_PAGE_CHARS = 7000


def _truncate(text: str, max_chars: int) -> str:
    text = text.strip()
    if len(text) > max_chars:
        return text[:max_chars] + "\n[... gekürzt]"
    return text


def read_page(url: str, max_chars: int = MAX_PAGE_CHARS) -> str:
    """Webseite über Jina Reader als Markdown-Text holen."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    with httpx.Client(timeout=_TIMEOUT, follow_redirects=True) as client:
        resp = client.get(JINA_READER + url)
        resp.raise_for_status()
    return _truncate(resp.text, max_chars) or "Die Seite ist leer."


def _parse_mcp_response(resp: httpx.Response) -> dict:
    """MCP-Antwort lesen — je nach Server JSON direkt oder als SSE-Event."""
    if "text/event-stream" in resp.headers.get("content-type", ""):
        for line in resp.text.splitlines():
            if line.startswith("data:"):
                return json.loads(line[5:].strip())
        raise ValueError("SSE-Antwort ohne data-Zeile")
    return json.loads(resp.text)


def exa_search(query: str, num_results: int = 5) -> str:
    """Websuche über Exa (kostenlos, ohne Key). Liefert Treffer als Text."""
    headers = {"Accept": "application/json, text/event-stream",
               "Content-Type": "application/json"}
    with httpx.Client(timeout=_TIMEOUT) as client:
        resp = client.post(EXA_MCP_URL, headers=headers, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "emil-research", "version": "1.0"}}})
        resp.raise_for_status()
        session_id = resp.headers.get("mcp-session-id")
        if session_id:
            headers["Mcp-Session-Id"] = session_id
        client.post(EXA_MCP_URL, headers=headers,
                    json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        resp = client.post(EXA_MCP_URL, headers=headers, json={
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "web_search_exa",
                       "arguments": {"query": query,
                                     "numResults": max(1, min(int(num_results), 10))}}})
        resp.raise_for_status()
    data = _parse_mcp_response(resp)
    if "error" in data:
        raise RuntimeError(f"Exa-Suche fehlgeschlagen: {data['error']}")
    content = data.get("result", {}).get("content") or []
    texts = [part.get("text", "") for part in content if part.get("type") == "text"]
    result = "\n".join(t for t in texts if t).strip()
    return _truncate(result, MAX_PAGE_CHARS) or "Keine Treffer."

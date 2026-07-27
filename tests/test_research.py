"""Tests für den Research-Agent (Exa + Jina Reader) und integrations/reach."""

from __future__ import annotations

import httpx
import pytest

from agents import research
from integrations import reach, web_search


@pytest.fixture
def config(tmp_path):
    from core.config import Config
    return Config(
        telegram_bot_token="x", allowed_user_id=1, openai_api_key="", orchestrator_model="m",
        agent_model="m", mock_llm=True, whisper_model="small", whisper_language="de",
        tts_voice="v", db_path=tmp_path / "test.db", log_level="INFO",
        log_file=tmp_path / "log.log", briefing_hour=8, timezone="Europe/Berlin",
        obsidian_vault_path=tmp_path / "vault", caldav_url="", caldav_username="u",
        caldav_app_password="p", caldav_calendar_name="", gmail_address="",
        gmail_app_password="", webde_address="", webde_app_password="",
        openwa_base_url="", openwa_api_key="", whatsapp_session="",
        whatsapp_allowed_number="", openwa_webhook_port=1, openwa_webhook_secret="",
        openwa_webhook_host="127.0.0.1", openwa_webhook_bind="127.0.0.1",
    )


def test_truncate_long_text():
    assert reach._truncate("a" * 20, 10).startswith("a" * 10)
    assert reach._truncate("a" * 20, 10).endswith("[... gekürzt]")
    assert reach._truncate("  kurz  ", 10) == "kurz"


def test_parse_mcp_response_sse_and_json():
    sse = httpx.Response(
        200, headers={"content-type": "text/event-stream"},
        text='event: message\ndata: {"result": {"ok": true}}\n\n')
    assert reach._parse_mcp_response(sse) == {"result": {"ok": True}}

    plain = httpx.Response(200, headers={"content-type": "application/json"},
                           text='{"result": {"ok": 1}}')
    assert reach._parse_mcp_response(plain) == {"result": {"ok": 1}}

    with pytest.raises(ValueError):
        reach._parse_mcp_response(httpx.Response(
            200, headers={"content-type": "text/event-stream"}, text="event: ping\n"))


def test_run_mock_mode_answers_without_network(config):
    reply = research.run(config, "Was ist neu bei OpenAI?")
    assert reply.startswith("[Mock]")


def test_run_falls_back_to_openai_search(config, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("Exa down")

    monkeypatch.setattr(research, "run_tool_loop", boom)
    monkeypatch.setattr(web_search, "search", lambda cfg, q: f"Fallback: {q}")
    assert research.run(config, "Testfrage") == "Fallback: Testfrage"


def test_tool_handlers_pass_arguments(monkeypatch):
    calls = []
    monkeypatch.setattr(reach, "exa_search", lambda q, n: calls.append(("s", q, n)) or "ok")
    monkeypatch.setattr(reach, "read_page", lambda u: calls.append(("r", u)) or "ok")
    assert research._HANDLERS["exa_search"](query="ki news", num_results=3) == "ok"
    assert research._HANDLERS["read_page"](url="https://lu.ma/berlin") == "ok"
    assert calls == [("s", "ki news", 3), ("r", "https://lu.ma/berlin")]

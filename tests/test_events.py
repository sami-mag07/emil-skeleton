"""Tests für den Event-Screenshot-Flow: Instagram-Screenshot -> Rückfrage ->
Ja/Daumen hoch trägt ein; Caption "trag das ein" trägt sofort ein."""

from __future__ import annotations

import asyncio
import time
from datetime import date

import pytest

from bot import whatsapp_openwa as wa
from core import contacts, events


class _FakeClient:
    def __init__(self):
        self.sent = []

    async def send_text(self, chat_id, text):
        self.sent.append((chat_id, text))


def _event(**overrides):
    base = {"title": "GenAI Meetup", "date": "2026-08-05", "start_time": "19:00",
            "end_time": None, "location": "Schmittz Bar Berlin", "details": "",
            "ts": time.time()}
    base.update(overrides)
    return base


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


@pytest.fixture
def saved(monkeypatch):
    calls = []

    def fake_save(config, event):
        calls.append(event)
        return f"Termin angelegt: „{event['title']}“"

    monkeypatch.setattr(events, "save_event", fake_save)
    return calls


# ------------------------------------------------------------------ Helfer

def test_wants_direct_entry():
    assert events.wants_direct_entry("trag das bitte ein")
    assert events.wants_direct_entry("in den Kalender damit")
    assert events.wants_direct_entry("Buche das")
    assert not events.wants_direct_entry("sieht cool aus oder?")
    assert not events.wants_direct_entry("")


def test_parse_confirmation():
    assert events.parse_confirmation("Ja") == "yes"
    assert events.parse_confirmation("ja bitte!") == "yes"
    assert events.parse_confirmation("\U0001f44d") == "yes"
    assert events.parse_confirmation("\U0001f44d\U0001f3fc") == "yes"  # Hautton
    assert events.parse_confirmation("Nein") == "no"
    assert events.parse_confirmation("nö") == "no"
    assert events.parse_confirmation("was kostet das?") is None


def test_apply_correction_sets_date_and_time():
    event = _event(date=None, start_time=None)
    assert events.apply_correction(event, "28.07. um 19 Uhr")
    assert event["date"].endswith("-07-28")
    assert date.fromisoformat(event["date"]) >= date.today()  # ohne Jahr: Zukunft
    assert event["start_time"] == "19:00"

    event = _event(start_time=None)
    assert events.apply_correction(event, "so gegen 20:30")
    assert event["start_time"] == "20:30"

    assert not events.apply_correction(_event(), "kein datum hier")


def test_summary_line_variants():
    line = events.summary_line(_event())
    assert "GenAI Meetup" in line and "05.08.2026" in line and "19:00 Uhr" in line
    assert "Mi" in line  # 05.08.2026 ist ein Mittwoch
    assert "Schmittz Bar" in line
    no_time = events.summary_line(_event(start_time=None))
    assert "ich nehme 19:00" in no_time
    assert "Datum nicht erkannt" in events.summary_line(_event(date=None))


def test_valid_date_and_time_guards():
    assert events._valid_date("2026-08-05") == "2026-08-05"
    assert events._valid_date("morgen") is None
    assert events._valid_date(None) is None
    assert events._valid_time("9:05") == "09:05"
    assert events._valid_time("25:00") is None
    assert events._valid_time(None) is None


# ------------------------------------------------------------------ Flow

def test_attachment_event_asks_before_saving(config, saved, monkeypatch):
    monkeypatch.setattr(contacts, "extract_profile", lambda *a, **k: None)
    monkeypatch.setattr(events, "extract_event", lambda *a, **k: _event())
    app, client = {}, _FakeClient()

    asyncio.run(wa._handle_attachment(app, config, client, "chat1", "m1", "",
                                      (b"img", "image/png", "s.png")))
    assert saved == []  # erst nachfragen
    assert app["pending_events"]["chat1"]["title"] == "GenAI Meetup"
    assert "eintragen" in client.sent[0][1]

    reply = asyncio.run(wa._finish_pending_event(app, config, "chat1", "ja"))
    assert "Termin angelegt" in reply
    assert saved and saved[0]["title"] == "GenAI Meetup"
    assert app["pending_events"] == {}


def test_attachment_with_direct_caption_saves_immediately(config, saved, monkeypatch):
    monkeypatch.setattr(contacts, "extract_profile", lambda *a, **k: None)
    monkeypatch.setattr(events, "extract_event", lambda *a, **k: _event())
    app, client = {}, _FakeClient()

    asyncio.run(wa._handle_attachment(app, config, client, "chat1", "m1",
                                      "trag das ein", (b"img", "image/png", "s.png")))
    assert saved and saved[0]["title"] == "GenAI Meetup"
    assert "Termin angelegt" in client.sent[0][1]
    assert app.get("pending_events", {}) == {}


def test_thumbs_up_reaction_confirms(config, saved):
    app = {"pending_events": {"chat1": _event()}}
    reply = asyncio.run(wa._finish_pending_event(app, config, "chat1", "\U0001f44d"))
    assert "Termin angelegt" in reply
    assert saved


def test_no_discards_pending_event(config, saved):
    app = {"pending_events": {"chat1": _event()}}
    reply = asyncio.run(wa._finish_pending_event(app, config, "chat1", "nein"))
    assert "nichts ein" in reply
    assert saved == []
    assert app["pending_events"] == {}


def test_missing_date_asks_then_reply_completes(config, saved, monkeypatch):
    monkeypatch.setattr(contacts, "extract_profile", lambda *a, **k: None)
    monkeypatch.setattr(events, "extract_event", lambda *a, **k: _event(date=None))
    app, client = {}, _FakeClient()

    asyncio.run(wa._handle_attachment(app, config, client, "chat1", "m1",
                                      "trag ein", (b"img", "image/png", "s.png")))
    assert saved == []  # ohne Datum kein Blind-Eintrag, auch bei direktem Auftrag
    assert "kein Datum" in client.sent[0][1]

    reply = asyncio.run(wa._finish_pending_event(app, config, "chat1", "28.07. 20 Uhr"))
    assert "Termin angelegt" in reply
    assert saved[0]["start_time"] == "20:00"


def test_unrelated_text_leaves_event_pending(config, saved):
    app = {"pending_events": {"chat1": _event()}}
    reply = asyncio.run(wa._finish_pending_event(app, config, "chat1",
                                                 "wie wird das wetter morgen?"))
    assert reply is None  # Nachricht läuft normal weiter
    assert app["pending_events"]["chat1"]["title"] == "GenAI Meetup"
    assert saved == []


def test_stale_pending_event_is_dropped(config, saved):
    app = {"pending_events": {"chat1": _event(ts=time.time() - 3600)}}
    reply = asyncio.run(wa._finish_pending_event(app, config, "chat1", "ja"))
    assert reply is None
    assert app["pending_events"] == {}
    assert saved == []

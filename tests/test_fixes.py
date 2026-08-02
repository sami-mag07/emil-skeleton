"""Tests für die Juli-Fixes: Inline-Webhook-Media, Termin-Löschen, Obsidian-Outbox,
Apple-Erinnerungs-Outbox."""

from __future__ import annotations

import base64
import json
from datetime import datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest

from bot.whatsapp_openwa import inline_media
from integrations import calendar_caldav, obsidian


# ------------------------------------------------------------ Inline-Media

def test_inline_media_decodes_base64_payload():
    blob = b"OggS-fake-audio"
    data = {"media": {"data": base64.b64encode(blob).decode(),
                      "mimetype": "audio/ogg; codecs=opus", "filename": "voice.oga"}}
    result = inline_media(data)
    assert result == (blob, "audio/ogg; codecs=opus", "voice.oga")


def test_inline_media_none_when_omitted_or_missing():
    assert inline_media({}) is None
    assert inline_media({"media": {"mimetype": "audio/ogg", "omitted": True}}) is None
    assert inline_media({"media": {"data": "kein base64!!!"}}) is None


# ---------------------------------------------------------- Audio-Marker

def test_split_audio_marker_detects_and_strips():
    from core.tts import split_audio_marker
    assert split_audio_marker("[[AUDIO]] Hallo du!") == (True, "Hallo du!")
    assert split_audio_marker("Hallo [[AUDIO]] du!") == (True, "Hallo  du!")
    assert split_audio_marker("Hallo du!") == (False, "Hallo du!")


# --------------------------------------------------------- Termin-Löschen

class _FakeComponent(dict):
    def get(self, key, default=None):
        return super().get(key, default)


class _FakeEvent:
    def __init__(self, summary: str, start: datetime):
        self.deleted = False
        self._comp = _FakeComponent(
            summary=summary, dtstart=SimpleNamespace(dt=start))

    @property
    def icalendar_component(self):
        return self._comp

    def delete(self):
        self.deleted = True


class _FakeCalendar:
    def __init__(self, events):
        self._events = events

    def search(self, **kwargs):
        return self._events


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


def _patch_calendar(monkeypatch, events):
    monkeypatch.setattr(calendar_caldav, "_calendar", lambda config: _FakeCalendar(events))


def test_delete_event_deletes_single_match(monkeypatch, config):
    tz = ZoneInfo("Europe/Berlin")
    ev = _FakeEvent("Zahnarzt", datetime.now(tz) + timedelta(days=1))
    _patch_calendar(monkeypatch, [ev])
    result = calendar_caldav.delete_event(config, "zahnarzt")
    assert ev.deleted
    assert "gelöscht" in result


def test_delete_event_refuses_on_multiple_matches(monkeypatch, config):
    tz = ZoneInfo("Europe/Berlin")
    events = [_FakeEvent("Meeting A", datetime.now(tz)),
              _FakeEvent("Meeting B", datetime.now(tz) + timedelta(days=2))]
    _patch_calendar(monkeypatch, events)
    result = calendar_caldav.delete_event(config, "meeting")
    assert not any(e.deleted for e in events)
    assert "Mehrere Treffer" in result


def test_delete_event_not_found(monkeypatch, config):
    _patch_calendar(monkeypatch, [])
    result = calendar_caldav.delete_event(config, "gibtsnicht")
    assert "Kein Termin" in result


# ------------------------------------------------------- Obsidian-Outbox

def test_create_note_copies_to_outbox(config):
    config.obsidian_vault_path.mkdir()
    result = obsidian.create_note(config, "Test Notiz", "Inhalt", folder="Inbox")
    assert "Notiz angelegt" in result
    assert (config.obsidian_vault_path / "Inbox" / "Test Notiz.md").exists()
    outbox_copy = config.db_path.parent / "obsidian-outbox" / "Inbox" / "Test Notiz.md"
    assert outbox_copy.exists()
    assert "Inhalt" in outbox_copy.read_text(encoding="utf-8")


# -------------------------------------------------- Apple-Erinnerungs-Outbox

def test_set_reminder_writes_apple_outbox(config):
    from agents.capture import _handlers

    handlers = _handlers(config)
    reply = handlers["set_reminder"]("Milch kaufen", "2026-07-20T09:30")
    assert "Apple-Erinnerungen" in reply

    files = list((config.db_path.parent / "apple-outbox").glob("reminder-*.json"))
    assert len(files) == 1
    payload = json.loads(files[0].read_text(encoding="utf-8"))
    assert payload == {"text": "Milch kaufen", "due": "2026-07-20T09:30"}

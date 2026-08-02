"""Tests für den LinkedIn-Kontakt-Flow: immer nachfragen, Caption als
Vorab-Kontext, TTL-Flush ohne Antwort."""

from __future__ import annotations

import asyncio
import time

import pytest

from bot import whatsapp_openwa as wa
from core import contacts


class _FakeClient:
    def __init__(self):
        self.sent = []

    async def send_text(self, chat_id, text):
        self.sent.append((chat_id, text))


def _contact(name="Max Muster"):
    return {"name": name, "headline": "CEO", "company": "Acme",
            "location": "Berlin", "details": "", "ts": time.time()}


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

    def fake_save(config, contact, context):
        calls.append((contact, context))
        return f"👤 {contact['name']} ist in deinem Netzwerk abgelegt"

    monkeypatch.setattr(contacts, "save_contact", fake_save)
    return calls


def test_attachment_with_caption_asks_anyway(config, saved, monkeypatch):
    contact = _contact()
    monkeypatch.setattr(contacts, "extract_profile", lambda *a, **k: dict(contact))
    app, client = {}, _FakeClient()

    async def run():
        await wa._handle_attachment(app, config, client, "chat1", "m1",
                                    "Vom Event gestern", (b"img", "image/png", "s.png"))
        for task in app.get("contact_flush_tasks", {}).values():
            task.cancel()

    asyncio.run(run())
    assert saved == []  # nicht sofort abgelegt — erst nachfragen
    assert app["pending_contacts"]["chat1"]["context0"] == "Vom Event gestern"
    assert "kennengelernt" in client.sent[0][1]


def test_reply_combines_caption_and_answer(config, saved):
    app = {"pending_contacts": {"chat1": {**_contact(), "context0": "Vom Event"}},
           "contact_flush_tasks": {}}

    async def run():
        return await wa._finish_pending_contact(app, config, "chat1", "Er macht KI-Startups")

    reply = asyncio.run(run())
    assert "abgelegt" in reply
    (_, context), = saved
    assert context == "Vom Event\nEr macht KI-Startups"
    assert app["pending_contacts"] == {}


def test_flush_saves_after_ttl_without_reply(config, saved, monkeypatch):
    monkeypatch.setattr(contacts, "PENDING_TTL_SECONDS", 0.01)
    contact = {**_contact(), "context0": "Caption"}
    client = _FakeClient()
    app = {"pending_contacts": {"chat1": contact}, "contact_flush_tasks": {}}

    asyncio.run(wa._flush_contact_later(app, config, client, "chat1", contact))
    (_, context), = saved
    assert context == "Caption"
    assert app["pending_contacts"] == {}
    assert client.sent


def test_owner_context_reads_steckbrief_or_stays_empty(config):
    from agents.orchestrator import _owner_context
    assert _owner_context(config) == ""  # Notiz existiert noch nicht
    note = config.obsidian_vault_path / "Über mich" / "Steckbrief.md"
    note.parent.mkdir(parents=True)
    note.write_text("# Steckbrief\nStudent & Founder aus Berlin", encoding="utf-8")
    context = _owner_context(config)
    assert "Student & Founder aus Berlin" in context
    assert "Über deinen Nutzer" in context


def test_build_note_has_netzwerk_link_and_tags():
    contact = {**_contact(), "tags": ["Sharing Economy", "#startup", "netzwerk", ""]}
    note = contacts.build_note(contact, "vom Event")
    head, body = note.split("# Max Muster")
    assert head.startswith("---\ntype: kontakt\n")
    assert "tags: [netzwerk, kontakt, sharing-economy, startup]" in head
    assert body.startswith("\n[[Netzwerk]]\n")
    assert "vom Event" in body


def test_build_note_without_tags_still_linked():
    note = contacts.build_note(_contact(), "")
    assert "tags: [netzwerk, kontakt]" in note
    assert "[[Netzwerk]]" in note


_VCARD = ("BEGIN:VCARD\nVERSION:3.0\nFN:Max Muster\nORG:Acme GmbH;\n"
          "TEL;type=CELL;waid=49171000000:+49 171 000000\nEND:VCARD")


def test_parse_vcard_extracts_name_org_phone():
    contact = contacts.parse_vcard(_VCARD)
    assert contact["name"] == "Max Muster"
    assert contact["company"] == "Acme GmbH"
    assert contact["details"] == "Telefon: +49 171 000000"
    assert contacts.is_fresh(contact)


def test_parse_vcard_multi_share_reads_first_card_only():
    two = _VCARD + "\nBEGIN:VCARD\nFN:Zweite Person\nTEL:+49 30 111\nEND:VCARD"
    assert contacts.parse_vcard(two)["name"] == "Max Muster"


def test_parse_vcard_rejects_non_vcard():
    assert contacts.parse_vcard("einfach nur Text") is None
    assert contacts.parse_vcard("BEGIN:VCARD\nVERSION:3.0\nEND:VCARD") is None


def test_shared_contact_asks_for_context(config, saved):
    app, client = {}, _FakeClient()

    async def run():
        await wa._handle_shared_contact(app, config, client, "chat1", _VCARD)
        for task in app.get("contact_flush_tasks", {}).values():
            task.cancel()

    asyncio.run(run())
    assert saved == []  # erst nachfragen, nicht sofort ablegen
    assert app["pending_contacts"]["chat1"]["name"] == "Max Muster"
    assert "kennengelernt" in client.sent[0][1]


def test_shared_contact_unreadable_payload(config, saved):
    app, client = {}, _FakeClient()
    asyncio.run(wa._handle_shared_contact(app, config, client, "chat1", "kaputt"))
    assert saved == []
    assert "nicht lesen" in client.sent[0][1]


def test_new_screenshot_flushes_old_pending(config, saved, monkeypatch):
    old = {**_contact("Alte Person"), "context0": "alter Kontext"}
    new = _contact("Neue Person")
    monkeypatch.setattr(contacts, "extract_profile", lambda *a, **k: dict(new))
    app = {"pending_contacts": {"chat1": old}, "contact_flush_tasks": {}}
    client = _FakeClient()

    async def run():
        await wa._handle_attachment(app, config, client, "chat1", "m2", "",
                                    (b"img", "image/png", "s.png"))
        for task in app.get("contact_flush_tasks", {}).values():
            task.cancel()

    asyncio.run(run())
    (saved_contact, context), = saved
    assert saved_contact["name"] == "Alte Person"
    assert context == "alter Kontext"
    assert app["pending_contacts"]["chat1"]["name"] == "Neue Person"

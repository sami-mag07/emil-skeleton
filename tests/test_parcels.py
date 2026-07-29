"""Paket-Radar: Sendungsnummern aus Mails erkennen und Status verfolgen."""

from __future__ import annotations

import pytest

from core import parcels
from db import store


@pytest.fixture
def db(tmp_path):
    return tmp_path / "test.db"


def mail(sender, subject, snippet=""):
    return {"from": sender, "subject": subject, "snippet": snippet, "date": ""}


def test_dhl_versandmail_wird_erkannt(db):
    note = parcels.extract(db, mail(
        "DHL <noreply@dhl.de>", "Ihre Sendung ist unterwegs",
        "Ihre Sendung mit der Sendungsnummer 00340434161094042557 kommt am Montag."))
    assert note is not None
    assert "DHL" in note and "ist unterwegs" in note
    assert "00340434161094042557" in note
    assert "dhl.de" in note                      # Verfolgungs-Link hängt dran
    rows = store.list_parcels(db)
    assert len(rows) == 1 and rows[0]["status"] == "unterwegs"


def test_gleiche_mail_meldet_nicht_zweimal(db):
    m = mail("DHL <noreply@dhl.de>", "Ihre Sendung ist unterwegs",
             "Sendungsnummer 00340434161094042557")
    assert parcels.extract(db, m) is not None
    assert parcels.extract(db, m) is None        # unveränderter Status: still


def test_statuswechsel_wird_gemeldet(db):
    parcels.extract(db, mail("DHL <noreply@dhl.de>", "Ihre Sendung ist unterwegs",
                             "Sendungsnummer 00340434161094042557"))
    note = parcels.extract(db, mail("DHL <noreply@dhl.de>", "Ihre Sendung wurde zugestellt",
                                    "Paket 00340434161094042557 wurde zugestellt."))
    assert note is not None and "ist da" in note
    assert store.list_parcels(db) == []          # zugestellte sind nicht mehr offen
    assert len(store.list_parcels(db, open_only=False)) == 1


def test_abholbereit_und_zustellversuch(db):
    note = parcels.extract(db, mail(
        "Hermes <info@myhermes.de>", "Paket liegt zur Abholung bereit",
        "Ihre Sendung 12345678901234 liegt im PaketShop."))
    assert "liegt zur Abholung bereit" in note
    note2 = parcels.extract(db, mail(
        "Hermes <info@myhermes.de>", "Zustellversuch",
        "Wir haben Sie nicht angetroffen, Sendung 12345678901234."))
    assert "konnte nicht zugestellt werden" in note2


def test_ups_und_amazon_muster(db):
    assert "UPS" in parcels.extract(db, mail(
        "UPS <auto-notify@ups.com>", "Ihre Lieferung",
        "Trackingnummer 1Z999AA10123456784 ist unterwegs."))
    assert "Amazon" in parcels.extract(db, mail(
        "Amazon.de <versand@amazon.de>", "Ihr Paket wurde versandt",
        "Sendungsnummer TBA303212345678"))


def test_rechnung_ohne_versandbezug_wird_ignoriert(db):
    assert parcels.extract(db, mail(
        "IONOS <rechnung@ionos.de>", "Ihre Rechnung 1234567890123456",
        "Rechnungsbetrag 12,00 EUR")) is None
    assert store.list_parcels(db) == []


def test_versandwort_ohne_bekannten_dienst_wird_ignoriert(db):
    assert parcels.extract(db, mail(
        "Shop <info@kleinershop.de>", "Deine Lieferung kommt bald",
        "Wir haben dein Paket fertig gemacht. Bestellnummer 998877665544")) is None


def test_upsert_meldet_nur_echte_aenderungen(db):
    assert store.upsert_parcel(db, "123", "dhl", "unterwegs", "Zalando") == "neu"
    assert store.upsert_parcel(db, "123", "dhl", "unterwegs") is None
    assert store.upsert_parcel(db, "123", "dhl", "zugestellt") == "update"
    row = store.list_parcels(db, open_only=False)[0]
    assert row["merchant"] == "Zalando" and row["delivered_ts"]


def test_briefing_zeigt_offene_pakete(db, tmp_path):
    from core import briefing, settings
    from core.config import Config

    config = Config(
        telegram_bot_token="x", allowed_user_id=1, openai_api_key="", orchestrator_model="m",
        agent_model="m", mock_llm=True, whisper_model="small", whisper_language="de",
        tts_voice="v", db_path=db, log_level="INFO", log_file=tmp_path / "log.log",
        briefing_hour=8, timezone="Europe/Berlin", obsidian_vault_path=tmp_path / "vault",
        caldav_url="", caldav_username="u", caldav_app_password="p", caldav_calendar_name="",
        gmail_address="", gmail_app_password="", webde_address="", webde_app_password="",
        openwa_base_url="", openwa_api_key="", whatsapp_session="", whatsapp_allowed_number="",
        openwa_webhook_port=1, openwa_webhook_secret="", openwa_webhook_host="127.0.0.1",
        openwa_webhook_bind="127.0.0.1",
    )
    data = {**briefing.sample_data(config),
            "parcels": [{"carrier": "dhl", "status": "unterwegs", "merchant": "Zalando"}]}
    s = {**settings.DEFAULTS, "briefing_parcels": True}
    assert "Pakete (1)" in briefing.build_briefing(config, s, data)
    assert "Pakete" not in briefing.build_briefing(config, {**s, "briefing_parcels": False}, data)


def test_waechter_meldet_paket_auch_bei_stillem_absender(db, tmp_path, monkeypatch):
    """PayPal/Amazon gelten als still bzw. Werbung, Versandmails sollen trotzdem kommen."""
    from core import email_watch
    from core.config import Config

    config = Config(
        telegram_bot_token="x", allowed_user_id=1, openai_api_key="", orchestrator_model="m",
        agent_model="m", mock_llm=True, whisper_model="small", whisper_language="de",
        tts_voice="v", db_path=db, log_level="INFO", log_file=tmp_path / "log.log",
        briefing_hour=8, timezone="Europe/Berlin", obsidian_vault_path=tmp_path / "vault",
        caldav_url="", caldav_username="u", caldav_app_password="p", caldav_calendar_name="",
        gmail_address="", gmail_app_password="", webde_address="", webde_app_password="",
        openwa_base_url="", openwa_api_key="", whatsapp_session="", whatsapp_allowed_number="",
        openwa_webhook_port=1, openwa_webhook_secret="", openwa_webhook_host="127.0.0.1",
        openwa_webhook_bind="127.0.0.1",
    )
    (db.parent / "email_watch_seen.json").write_text("[]")   # keine Baseline mehr

    versandmail = {"id": "<1@dhl>", "from": "DHL Paket <noreply@dhl.de>",
                   "subject": "Ihre Sendung ist unterwegs", "date": "",
                   "snippet": "Sendungsnummer 00340434161094042557"}
    monkeypatch.setattr(email_watch.email_imap, "fetch_all",
                        lambda config, limit, snippet_len: {"webde": {"ok": True, "mails": [versandmail]}})

    notes = email_watch.check(config)
    assert any("DHL" in n for n in notes)
    assert len(store.list_parcels(db)) == 1
    assert email_watch.check(config) == []      # zweite Runde: schon gesehen

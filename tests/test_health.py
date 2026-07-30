"""Verbindungsprüfungen: sagen sie in Klartext, was wirklich los ist?"""

from __future__ import annotations

import pytest

from core import health
from core.config import Config


def make_config(tmp_path, **overrides):
    base = dict(
        telegram_bot_token="x", allowed_user_id=1, openai_api_key="", orchestrator_model="m",
        agent_model="m", mock_llm=True, whisper_model="small", whisper_language="de",
        tts_voice="v", db_path=tmp_path / "test.db", log_level="INFO",
        log_file=tmp_path / "log.log", briefing_hour=8, timezone="Europe/Berlin",
        obsidian_vault_path=None, caldav_url="", caldav_username="u",
        caldav_app_password="", caldav_calendar_name="", gmail_address="",
        gmail_app_password="", webde_address="", webde_app_password="",
        openwa_base_url="", openwa_api_key="", whatsapp_session="",
        whatsapp_allowed_number="", openwa_webhook_port=1, openwa_webhook_secret="",
        openwa_webhook_host="127.0.0.1", openwa_webhook_bind="127.0.0.1",
    )
    base.update(overrides)
    return Config(**base)


def test_unbekanntes_werkzeug(tmp_path):
    r = health.check(make_config(tmp_path), "gibtsnicht")
    assert r["ok"] is False and "keine Prüfung" in r["text"]


def test_fehlende_zugangsdaten_werden_benannt(tmp_path):
    config = make_config(tmp_path)
    assert "OPENAI_API_KEY" in health.check(config, "openai")["text"]
    assert "CALDAV_APP_PASSWORD" in health.check(config, "icloud")["text"]
    assert "OBSIDIAN_VAULT_PATH" in health.check(config, "obsidian")["text"]
    assert "Postfach" in health.check(config, "email")["text"]
    assert "OPENWA" in health.check(config, "whatsapp")["text"]


def test_obsidian_zaehlt_notizen(tmp_path):
    vault = tmp_path / "vault"
    (vault / "Netzwerk").mkdir(parents=True)
    (vault / "eins.md").write_text("a")
    (vault / "Netzwerk" / "zwei.md").write_text("b")
    r = health.check(make_config(tmp_path, obsidian_vault_path=vault), "obsidian")
    assert r["ok"] and "2 Notizen" in r["text"]


def test_obsidian_meldet_fehlenden_ordner(tmp_path):
    r = health.check(make_config(tmp_path, obsidian_vault_path=tmp_path / "weg"), "obsidian")
    assert r["ok"] is False and "nicht gefunden" in r["text"]


def test_applepay_ohne_schluessel(tmp_path, monkeypatch):
    monkeypatch.delenv("EXPENSE_HOOK_SECRET", raising=False)
    r = health.check(make_config(tmp_path), "applepay")
    assert r["ok"] is False and "EXPENSE_HOOK_SECRET" in r["text"]


def test_applepay_wartet_auf_erste_buchung(tmp_path, monkeypatch):
    monkeypatch.setenv("EXPENSE_HOOK_SECRET", "geheim")
    r = health.check(make_config(tmp_path), "applepay")
    assert r["ok"] is False and "Kurzbefehl" in r["text"]


def test_applepay_meldet_buchungen(tmp_path, monkeypatch):
    from db import store

    monkeypatch.setenv("EXPENSE_HOOK_SECRET", "geheim")
    config = make_config(tmp_path)
    store.add_expense(config.db_path, 12.5, "EUR", "REWE", "apple-pay", "Einkauf")
    r = health.check(config, "applepay")
    assert r["ok"] and "1 Buchungen" in r["text"]


def test_openai_erkennt_abgelehnten_schluessel(tmp_path, monkeypatch):
    class Antwort:
        status_code = 401

    monkeypatch.setattr(health.httpx, "get", lambda *a, **k: Antwort())
    r = health.check(make_config(tmp_path, openai_api_key="sk-falsch"), "openai")
    assert r["ok"] is False and "abgelehnt" in r["text"]


def test_email_meldet_pro_konto(tmp_path, monkeypatch):
    from integrations import email_imap

    config = make_config(tmp_path, gmail_address="a@gmail.com", webde_address="b@web.de")
    ergebnisse = {"gmail": {"ok": False, "error": "gmail: Login fehlgeschlagen"},
                  "webde": {"ok": True, "mails": []}}
    monkeypatch.setattr(email_imap, "fetch_account",
                        lambda config, konto, **k: ergebnisse[konto])
    r = health.check(config, "email")
    assert r["ok"] is False
    # Kein doppeltes Präfix: nicht „Gmail: gmail: …"
    assert "Gmail: Login fehlgeschlagen" in r["text"] and "web.de: verbunden" in r["text"]


def test_ausnahme_wird_zur_lesbaren_zeile(tmp_path, monkeypatch):
    monkeypatch.setitem(health._CHECKS, "openai",
                        lambda config: (_ for _ in ()).throw(RuntimeError("kaputt")))
    r = health.check(make_config(tmp_path), "openai")
    assert r["ok"] is False and "kaputt" in r["text"]

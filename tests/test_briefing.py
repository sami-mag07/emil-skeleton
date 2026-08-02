"""Briefing-Länge & Filter — alles, was der Nutzer im Dashboard einstellen kann."""

from __future__ import annotations

import pytest

from core import briefing, settings
from core.config import Config


@pytest.fixture
def config(tmp_path):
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


EVENTS = [
    {"when": "So 26.07. 09:00", "title": "Geburtstagsfeier", "location": "Berlin Mitte",
     "date": "2026-07-26", "time": "09:00", "all_day": False},
    {"when": "So 26.07. 14:00", "title": "Nebenjob Schicht", "location": "",
     "date": "2026-07-26", "time": "14:00", "all_day": False},
    {"when": "Mo 27.07. (ganztägig)", "title": "Ganztags-Workshop", "location": "",
     "date": "2026-07-27", "time": None, "all_day": True},
]

MAILS = [
    {"from": '"StagePool" <info@stagepool.de>', "subject": "Statisten gesucht", "date": ""},
    {"from": "PayPal <service@paypal.de>", "subject": "Beleg für Ihre Zahlung", "date": ""},
    {"from": '"Dein Miro-Team" <no-reply@miro.com>', "subject": "Neuigkeiten", "date": ""},
    {"from": "Alex <alex@example.com>", "subject": "Wochenende am See", "date": ""},
]


@pytest.fixture
def stubbed(monkeypatch):
    """Kalender, Mails, To-dos und Rechnungen durch feste Testdaten ersetzen."""
    monkeypatch.setattr(briefing, "_load_events", lambda config, days: [
        e for e in EVENTS if days > 1 or e["date"] == "2026-07-26"
    ])
    monkeypatch.setattr(briefing.email_imap, "fetch_all",
                        lambda config, limit, unseen_only: {"web": {"ok": True, "mails": MAILS}})
    monkeypatch.setattr(briefing.store, "list_todos",
                        lambda db: [{"id": i, "text": f"Aufgabe {i}"} for i in range(1, 6)])
    monkeypatch.setattr(briefing.store, "list_invoices", lambda db: [])


def build(config, **overrides):
    s = {**settings.DEFAULTS, "briefing_todos": True, **overrides}
    return briefing.build_briefing(config, s)


def test_kompakt_ist_kuerzer_als_ausfuehrlich(config, stubbed):
    kompakt = build(config, briefing_detail="kompakt")
    lang = build(config, briefing_detail="ausfuehrlich")
    kurz = build(config, briefing_detail="ultrakurz")
    assert len(kurz) < len(kompakt) < len(lang)


def test_ultrakurz_bleibt_wenige_zeilen(config, stubbed):
    text = build(config, briefing_detail="ultrakurz")
    assert len(text.splitlines()) <= 5


def test_mail_filter_wirft_belege_und_newsletter_raus(config, stubbed):
    gefiltert = build(config, briefing_mail_filter=True)
    assert "PayPal" not in gefiltert and "Miro" not in gefiltert
    assert "Alex" in gefiltert
    ungefiltert = build(config, briefing_mail_filter=False)
    assert "PayPal" in ungefiltert


def test_massenmails_fliegen_raus(config, stubbed, monkeypatch):
    """Newsletter erkennt Emil am Abmelde-Header, nicht am Absendernamen."""
    mails = [
        {"from": "Deputy Departement <hi@deputy.de>", "subject": "COUNTING HOURS",
         "date": "", "bulk": True},
        {"from": "Anne <anne@web.de>", "subject": "Ostsee", "date": "", "bulk": False},
    ]
    monkeypatch.setattr(briefing.email_imap, "fetch_all",
                        lambda config, limit, unseen_only: {"web": {"ok": True, "mails": mails}})
    assert "Deputy" not in build(config, briefing_mail_filter=True)
    assert "Deputy" in build(config, briefing_mail_filter=False)


def test_mail_max_begrenzt_die_liste(config, stubbed):
    text = build(config, briefing_mail_filter=False, briefing_mail_max=2)
    assert "und 2 weitere." in text


def test_mail_max_null_zeigt_nur_die_anzahl(config, stubbed):
    text = build(config, briefing_mail_filter=False, briefing_mail_max=0)
    assert "4 neue Mails." in text
    assert "Statisten gesucht" not in text


def test_nur_heute_laesst_morgen_weg(config, stubbed):
    heute_only = build(config, briefing_cal_days=1)
    assert "Ganztags-Workshop" not in heute_only
    zwei_tage = build(config, briefing_cal_days=2)
    assert "Ganztags-Workshop" in zwei_tage


def test_ort_nur_wenn_gewuenscht(config, stubbed):
    assert "Berlin Mitte" not in build(config, briefing_cal_location=False)
    assert "Berlin Mitte" in build(config, briefing_cal_location=True)


def test_begruessung_abschaltbar(config, stubbed):
    assert build(config, briefing_greeting=True).startswith("Guten Morgen")
    assert not build(config, briefing_greeting=False).startswith("Guten Morgen")


def test_abgeschaltete_sektionen_fehlen(config, stubbed):
    text = build(config, briefing_emails=False, briefing_todos=False, briefing_calendar=False)
    assert "Nichts Neues" in text
    assert "Mails" not in text


def test_todo_max_begrenzt(config, stubbed):
    text = build(config, briefing_todo_max=2)
    assert "To-dos (5 offen)" in text
    assert "und 3 weitere." in text


def test_kalenderfehler_bricht_das_briefing_nicht(config, stubbed, monkeypatch):
    def boom(config, days):
        raise RuntimeError("CalDAV weg")

    monkeypatch.setattr(briefing, "_load_events", boom)
    text = build(config)
    assert "Kalender nicht erreichbar." in text
    assert "Alex" in text  # Mails kommen trotzdem


def test_settings_validiert_die_neuen_felder(monkeypatch, tmp_path):
    monkeypatch.setenv("DB_PATH", str(tmp_path / "a.db"))
    saved = settings.save({"briefing_detail": "quatsch", "briefing_cal_days": 99,
                           "briefing_mail_max": -5})
    assert saved["briefing_detail"] == "kompakt"   # ungültiger Wert wird verworfen
    assert saved["briefing_cal_days"] == 7
    assert saved["briefing_mail_max"] == 0


def test_tasks_sektion_ohne_events(config, stubbed, monkeypatch):
    tasks = [
        {"id": 7, "kind": "task", "title": "NTA-Pitchdeck aktualisieren"},
        {"id": 8, "kind": "event", "title": "Meetup: KI in der Praxis"},
    ]
    monkeypatch.setattr(briefing.store, "list_tasks", lambda db, *a, **k: tasks)
    text = build(config, briefing_tasks=True)
    assert "NTA-Pitchdeck aktualisieren" in text
    assert "Meetup: KI in der Praxis" not in text  # Events leben im Kalender-Tab
    assert "Tasks" not in build(config, briefing_tasks=False)


def test_tasks_ultrakurz_nur_anzahl(config, stubbed, monkeypatch):
    monkeypatch.setattr(briefing.store, "list_tasks",
                        lambda db, *a, **k: [{"id": i, "kind": "task", "title": f"T{i}"} for i in range(4)])
    text = build(config, briefing_tasks=True, briefing_detail="ultrakurz")
    assert "Tasks: 4 offen" in text


def test_vorschau_nutzt_beispieldaten_ohne_abfragen(config, monkeypatch):
    """Die Dashboard-Vorschau darf weder Kalender noch Postfach anfassen."""
    def verboten(*a, **k):
        raise AssertionError("Vorschau hat echte Daten abgefragt")

    monkeypatch.setattr(briefing, "_load_events", verboten)
    monkeypatch.setattr(briefing.email_imap, "fetch_all", verboten)
    monkeypatch.setattr(briefing.store, "list_todos", verboten)
    monkeypatch.setattr(briefing.store, "list_tasks", verboten)
    monkeypatch.setattr(briefing.store, "list_invoices", verboten)

    s = {**settings.DEFAULTS, "briefing_todos": True, "briefing_tasks": True}
    text = briefing.build_briefing(config, s, briefing.sample_data(config))
    assert "Team-Call" in text
    assert "Alex" in text
    assert "Highlights der Woche" not in text   # Massenmail bleibt gefiltert
    assert "Hosting-Anbieter" in text


def test_beispiel_termine_folgen_der_tage_einstellung(config):
    data = briefing.sample_data(config)
    s = {**settings.DEFAULTS, "briefing_cal_days": 1}
    assert "Meetup: KI in der Praxis" not in briefing.build_briefing(config, s, data)
    s = {**settings.DEFAULTS, "briefing_cal_days": 2}
    assert "Meetup: KI in der Praxis" in briefing.build_briefing(config, s, data)

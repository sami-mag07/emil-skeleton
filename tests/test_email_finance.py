"""Finanz-Mails (PayPal, Sparkasse-Kontowecker) + Events ohne Kategorie."""

from core.email_watch import extract_finance
from db import store


def test_paypal_payment_recorded(tmp_path):
    db = tmp_path / "t.db"
    note = extract_finance(db, {
        "from": "PayPal <service@paypal.de>",
        "subject": "Sie haben 12,34 EUR an Spotify AB gesendet",
        "snippet": "Zahlungsbestätigung …",
    })
    assert note and "12,34" in note
    e = store.list_expenses(db, days=1)[0]
    assert e["amount"] == 12.34 and e["source"] == "paypal"
    assert "Spotify" in e["merchant"]


def test_paypal_incoming_money_is_income(tmp_path):
    db = tmp_path / "t.db"
    note = extract_finance(db, {
        "from": "service@paypal.de",
        "subject": "Max Mustermann hat Ihnen 50,00 EUR gesendet",
        "snippet": "Sie haben Geld erhalten.",
    })
    assert note
    assert store.list_expenses(db, days=1) == []
    assert store.month_income(db) == 50.0


def test_paypal_login_mail_ignored(tmp_path):
    db = tmp_path / "t.db"
    assert extract_finance(db, {
        "from": "service@paypal.de",
        "subject": "Neue Anmeldung in Ihrem Konto",
        "snippet": "Wir haben eine Anmeldung festgestellt.",
    }) is None


def test_sparkasse_kontowecker_income(tmp_path):
    db = tmp_path / "t.db"
    note = extract_finance(db, {
        "from": "kontowecker@sparkasse.de",
        "subject": "Kontowecker: Geldeingang",
        "snippet": "Auf Ihrem Konto ist eine Gutschrift von 250,00 EUR eingegangen.",
    })
    assert note and "250,00" in note
    assert store.month_income(db) == 250.0


def test_sparkasse_card_payment_not_double_counted(tmp_path):
    db = tmp_path / "t.db"
    assert extract_finance(db, {
        "from": "kontowecker@sparkasse.de",
        "subject": "Kontowecker: Umsatz",
        "snippet": "Kartenzahlung 14,90 EUR wurde belastet.",
    }) is None
    assert store.list_expenses(db, days=1) == []


def test_event_task_has_no_category(tmp_path):
    db = tmp_path / "t.db"
    store.add_task(db, "Event: NTA Meetup Berlin", why="Passt zu NTA",
                   kind="event", url="https://lu.ma/x", source="event-scout")
    t = store.list_tasks(db, "open")[0]
    assert t["category"] is None
    # recategorize räumt fälschlich gesetzte Event-Kategorien auf
    import sqlite3
    with sqlite3.connect(db) as conn:
        conn.execute("UPDATE tasks SET category = 'NTA'")
    assert store.recategorize_items(db) == 1
    assert store.list_tasks(db, "open")[0]["category"] is None

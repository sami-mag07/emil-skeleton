import time

from db import store


def test_todo_roundtrip(tmp_path):
    db = tmp_path / "test.db"
    tid = store.add_todo(db, "Milch kaufen")
    todos = store.list_todos(db)
    assert [t["text"] for t in todos] == ["Milch kaufen"]
    assert store.complete_todo(db, tid) is True
    assert store.list_todos(db) == []
    assert store.complete_todo(db, tid) is False  # schon erledigt


def test_reminder_due_flow(tmp_path):
    db = tmp_path / "test.db"
    now = time.time()
    rid = store.add_reminder(db, "Anrufen", now - 5)      # schon fällig
    store.add_reminder(db, "Später", now + 3600)          # noch nicht
    due = store.due_reminders(db, now)
    assert [r["id"] for r in due] == [rid]
    store.mark_reminder_sent(db, rid)
    assert store.due_reminders(db, now) == []
    assert len(store.list_reminders(db)) == 1  # nur die ausstehende


def test_invoice_flow(tmp_path):
    db = tmp_path / "test.db"
    iid = store.add_invoice(db, "Vodafone", 39.99, "EUR", "2026-07-15")
    open_invoices = store.list_invoices(db)
    assert open_invoices[0]["vendor"] == "Vodafone"
    assert store.mark_invoice_paid(db, iid) is True
    assert store.list_invoices(db) == []


def test_waitlist_dedupe(tmp_path):
    from db import store
    db = tmp_path / "t.db"
    assert store.add_waitlist(db, "a@b.de", "pro") is True
    assert store.add_waitlist(db, "a@b.de") is False  # Duplikat
    assert store.waitlist_count(db) == 1

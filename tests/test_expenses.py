"""Tests: Ausgaben (Apple-Pay-Webhook-Helfer) + To-do-Dedupe/Reopen."""

from db import store
from web.dashboard import _parse_amount


def test_add_todo_dedupes_open(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_todo(db, "Blumen kaufen")
    b = store.add_todo(db, "  blumen kaufen ")
    assert a == b
    assert len(store.list_todos(db)) == 1


def test_add_todo_allows_redo_after_done(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_todo(db, "Blumen kaufen")
    assert store.complete_todo(db, a)
    b = store.add_todo(db, "Blumen kaufen")
    assert b != a  # erledigt -> neues To-do ist erlaubt


def test_reopen_todo(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_todo(db, "Portfolio")
    assert store.complete_todo(db, a)
    assert store.reopen_todo(db, a)
    assert not store.reopen_todo(db, a)  # schon offen
    todos = store.list_todos(db)
    assert len(todos) == 1 and not todos[0]["done"]


def test_add_and_list_expenses(tmp_path):
    db = tmp_path / "t.db"
    store.add_expense(db, 4.5, merchant="Bäcker")
    store.add_expense(db, 12.0, merchant="REWE", source="manuell")
    rows = store.list_expenses(db, days=1)
    assert len(rows) == 2
    assert round(sum(r["amount"] for r in rows), 2) == 16.5
    assert rows[0]["merchant"] == "REWE"  # neueste zuerst


def test_parse_amount_formats():
    assert _parse_amount("12,34 €") == 12.34
    assert _parse_amount("1.234,56 €") == 1234.56
    assert _parse_amount("12.34") == 12.34
    assert _parse_amount(7) == 7.0
    assert _parse_amount("Müll") is None
    assert _parse_amount("-5") is None
    assert _parse_amount(0) is None

"""Kategorien für To-dos/Tasks/Ausgaben + Konten & Depot."""

from db import store


def test_todo_auto_category(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_todo(db, "NTA Warteliste-Mails beantworten")
    b = store.add_todo(db, "Mathe Klausur lernen")
    c = store.add_todo(db, "Irgendwas ohne Stichwort")
    todos = {t["id"]: t for t in store.list_todos(db)}
    assert todos[a]["category"] == "NTA"
    assert todos[b]["category"] == "Schule"
    assert todos[c]["category"] == "Allgemeines"


def test_recategorize_items(tmp_path):
    """Alt-Einträge (NULL/'Sonstiges') werden neu zugeordnet, konkrete bleiben."""
    import sqlite3
    import time
    db = tmp_path / "t.db"
    a = store.add_todo(db, "NTA Pitch üben")
    store.set_todo_category(db, a, "Privat")  # manuell, gültig -> bleibt
    with sqlite3.connect(db) as conn:  # Alt-Zustände simulieren
        conn.execute("INSERT INTO todos (created_ts, text, category) VALUES (?, ?, NULL)",
                     (time.time(), "Emil Briefing testen"))
        conn.execute("INSERT INTO todos (created_ts, text, category) VALUES (?, ?, 'Sonstiges')",
                     (time.time(), "Mathe Klausur lernen"))
    changed = store.recategorize_items(db)
    todos = store.list_todos(db)
    cats = {t["text"]: t["category"] for t in todos}
    assert cats["NTA Pitch üben"] == "Privat"
    assert cats["Emil Briefing testen"] == "Emil"
    assert cats["Mathe Klausur lernen"] == "Schule"
    assert changed == 2


def test_todo_explicit_and_recategorize(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_todo(db, "Etwas erledigen", category="Privat")
    assert store.list_todos(db)[0]["category"] == "Privat"
    assert store.set_todo_category(db, a, "Emil")
    assert not store.set_todo_category(db, a, "GibtEsNicht")
    assert store.list_todos(db)[0]["category"] == "Emil"


def test_task_auto_category(tmp_path):
    db = tmp_path / "t.db"
    store.add_task(db, "Beacon Landingpage deployen", why="Demo nächste Woche")
    task = store.list_tasks(db, "open")[0]
    assert task["category"] == "Beacon"
    assert store.set_task_category(db, task["id"], "NTA")
    assert store.list_tasks(db, "open")[0]["category"] == "NTA"


def test_expense_auto_category(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_expense(db, 12.5, merchant="REWE Berlin")
    b = store.add_expense(db, 9.99, merchant="Netflix")
    c = store.add_expense(db, 5.0, merchant="Kiosk XY")
    d = store.add_expense(db, 62.0, merchant="Sprint Tankstelle")
    e = store.add_expense(db, 11.0, merchant="McDonald's")
    f = store.add_expense(db, 18.5, merchant="Uber Eats")  # vor „uber" (Auto)
    rows = {x["id"]: x for x in store.list_expenses(db, days=1)}
    assert rows[a]["category"] == "Lebensmittel"
    assert rows[b]["category"] == "Abos & Digital"
    assert rows[c]["category"] == "Sonstiges"
    assert rows[d]["category"] == "Auto & Transport"
    assert rows[e]["category"] == "Restaurants & Cafés"
    assert rows[f]["category"] == "Restaurants & Cafés"
    assert store.set_expense_category(db, c, "Freizeit")
    assert not store.set_expense_category(db, c, "GibtEsNicht")


def test_recategorize_expenses(tmp_path):
    """Alte/ungültige Kategorien werden neu einsortiert, manuelle bleiben."""
    db = tmp_path / "t.db"
    a = store.add_expense(db, 12.5, merchant="REWE", category="Essen & Trinken")  # Alt-Name
    b = store.add_expense(db, 30.0, merchant="Shell")
    store.set_expense_category(db, b, "Freizeit")  # manuell gesetzt, gültig
    changed = store.recategorize_expenses(db)
    rows = {x["id"]: x for x in store.list_expenses(db, days=1)}
    assert rows[a]["category"] == "Lebensmittel"
    assert rows[b]["category"] == "Freizeit"
    assert changed == 1


def test_expense_details_and_update(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_expense(db, 14.9, merchant="REWE")
    store.add_expense(db, 22.1, merchant="rewe ")  # gleicher Händler, andere Schreibweise
    store.add_expense(db, 9.99, merchant="Netflix")
    d = store.expense_details(db, a)
    assert d["merchant_count"] == 2
    assert round(d["merchant_total"], 2) == 37.0
    assert store.expense_details(db, 9999) is None
    assert store.update_expense(db, a, merchant="REWE City", note="Wocheneinkauf",
                                category="Lebensmittel")
    d = store.expense_details(db, a)
    assert d["merchant"] == "REWE City" and d["note"] == "Wocheneinkauf"
    assert d["merchant_count"] == 1  # neuer Name -> eigene Statistik


def test_accounts_crud(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_account(db, "DKB", "konto", 1500.0)
    store.add_account(db, "PayPal", "wallet", 87.3)
    assert store.update_account(db, a, balance=1600.0)
    accounts = store.list_accounts(db)
    assert len(accounts) == 2 and accounts[0]["balance"] == 1600.0
    assert store.delete_account(db, a)
    assert len(store.list_accounts(db)) == 1


def test_holdings_crud(tmp_path):
    db = tmp_path / "t.db"
    h = store.add_holding(db, "aapl", 3, 180.0)
    row = store.list_holdings(db)[0]
    assert row["symbol"] == "AAPL" and row["quantity"] == 3
    assert store.delete_holding(db, h)
    assert store.list_holdings(db) == []


def test_migration_adds_category_to_existing_db(tmp_path):
    """Alte DB ohne category-Spalte wird beim ersten Zugriff migriert."""
    import sqlite3
    import time
    db = tmp_path / "old.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE todos (id INTEGER PRIMARY KEY AUTOINCREMENT,"
                 " created_ts REAL NOT NULL, text TEXT NOT NULL,"
                 " done INTEGER NOT NULL DEFAULT 0, done_ts REAL)")
    conn.execute("INSERT INTO todos (created_ts, text) VALUES (?, ?)",
                 (time.time(), "Alt-Eintrag"))
    conn.commit()
    conn.close()
    todos = store.list_todos(db)
    assert todos[0]["category"] is None  # Bestand bleibt unkategorisiert
    store.add_todo(db, "NTA Pitch üben")
    assert store.list_todos(db)[-1]["category"] == "NTA"


def test_budgets_and_alerts(tmp_path):
    db = tmp_path / "t.db"
    assert store.set_budget(db, "Lebensmittel", 100.0)
    assert not store.set_budget(db, "GibtEsNicht", 50.0)
    store.add_expense(db, 85.0, merchant="REWE")
    alerts = store.check_budget_alerts(db)
    assert len(alerts) == 1 and alerts[0]["level"] == 80
    assert store.check_budget_alerts(db) == []  # nicht doppelt melden
    store.add_expense(db, 20.0, merchant="Lidl")
    alerts = store.check_budget_alerts(db)
    assert len(alerts) == 1 and alerts[0]["level"] == 100
    assert store.set_budget(db, "Lebensmittel", 0)  # löschen
    assert store.list_budgets(db) == []


def test_detect_subscriptions(tmp_path):
    import sqlite3, time
    db = tmp_path / "t.db"
    now = time.time()
    with sqlite3.connect(db) as conn:
        store._connect(db).close()  # Schema anlegen
        for i in range(3):  # Netflix monatlich
            conn.execute("INSERT INTO expenses (created_ts, amount, merchant) VALUES (?, ?, ?)",
                         (now - i * 30 * 86400, 9.99, "Netflix"))
        conn.execute("INSERT INTO expenses (created_ts, amount, merchant) VALUES (?, ?, ?)",
                     (now, 23.5, "REWE"))  # einmalig
        conn.execute("INSERT INTO expenses (created_ts, amount, merchant) VALUES (?, ?, ?)",
                     (now - 10 * 86400, 55.0, "REWE"))  # anderer Betrag, kein Rhythmus
    subs = store.detect_subscriptions(db)
    assert len(subs) == 1
    assert subs[0]["merchant"] == "Netflix" and subs[0]["rhythm"] == "monatlich"


def test_goals_incomes_networth(tmp_path):
    db = tmp_path / "t.db"
    g = store.add_goal(db, "MacBook", 2000.0)
    assert store.update_goal(db, g, add=150.0)
    assert store.list_goals(db)[0]["saved"] == 150.0
    assert store.update_goal(db, g, saved=500.0)
    assert store.list_goals(db)[0]["saved"] == 500.0
    assert store.delete_goal(db, g)
    store.add_income(db, 1200.0, "manuell", "NTA")
    assert store.month_income(db) == 1200.0
    store.snapshot_networth(db, 1000.0, 500.0)
    store.snapshot_networth(db, 1100.0, 500.0)  # gleicher Tag -> überschreibt
    points = store.list_networth(db)
    assert len(points) == 1 and points[0]["accounts_total"] == 1100.0


def test_update_todo_and_task(tmp_path):
    db = tmp_path / "t.db"
    a = store.add_todo(db, "NTA Pitch üben")
    assert store.update_todo(db, a, text="NTA Pitch fertig machen", category="Privat")
    t = store.list_todos(db)[0]
    assert t["text"] == "NTA Pitch fertig machen" and t["category"] == "Privat"
    assert not store.update_todo(db, a, text="  ", category="GibtEsNicht")
    k = store.add_task(db, "Beacon deployen")
    assert store.update_task(db, k, title="Beacon live schalten", category="Beacon")
    task = store.list_tasks(db, "open")[0]
    assert task["title"] == "Beacon live schalten" and task["category"] == "Beacon"

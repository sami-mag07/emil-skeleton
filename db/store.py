"""SQLite-Speicher für To-dos, Notizen, Erinnerungen und Rechnungen.

Gleiche Datei wie das Nachrichten-Log (data/assistant.db), eigene Tabellen.
Alle Funktionen sind blockierend – im Bot über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

_SCHEMA = """
CREATE TABLE IF NOT EXISTS todos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    text       TEXT NOT NULL,
    done       INTEGER NOT NULL DEFAULT 0,
    done_ts    REAL
);
CREATE TABLE IF NOT EXISTS notes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'notiz',  -- 'notiz' | 'idee'
    text       TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS reminders (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    due_ts     REAL NOT NULL,
    text       TEXT NOT NULL,
    sent       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS tasks (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'task',  -- 'task' | 'event'
    title      TEXT NOT NULL,
    why        TEXT,                          -- Begründung des Managers
    url        TEXT,                          -- z.B. Luma-Event-Link
    source     TEXT,                          -- 'manager' | 'event-scout' | 'todo:<id>'
    status     TEXT NOT NULL DEFAULT 'open'   -- open | done | dismissed
);
CREATE TABLE IF NOT EXISTS waitlist (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    email      TEXT NOT NULL UNIQUE,
    tier       TEXT
);
CREATE TABLE IF NOT EXISTS invoices (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    vendor     TEXT NOT NULL,
    amount     REAL,
    currency   TEXT DEFAULT 'EUR',
    due_date   TEXT,            -- ISO-Datum 'YYYY-MM-DD' oder NULL
    note       TEXT,
    paid       INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS expenses (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    amount     REAL NOT NULL,
    currency   TEXT DEFAULT 'EUR',
    merchant   TEXT,
    source     TEXT DEFAULT 'apple-pay',  -- 'apple-pay' | 'manuell'
    note       TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    name       TEXT NOT NULL,
    kind       TEXT NOT NULL DEFAULT 'konto',  -- 'konto' | 'wallet' | 'cash'
    balance    REAL NOT NULL DEFAULT 0,
    currency   TEXT DEFAULT 'EUR'
);
CREATE TABLE IF NOT EXISTS holdings (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    symbol     TEXT NOT NULL,               -- Yahoo-Symbol, z.B. AAPL, SAP.DE, BTC-EUR
    quantity   REAL NOT NULL,
    buy_price  REAL                          -- Einstandskurs pro Stück (optional)
);
CREATE TABLE IF NOT EXISTS budgets (
    category   TEXT PRIMARY KEY,             -- Ausgaben-Kategorie
    amount     REAL NOT NULL                 -- Monatslimit in EUR
);
CREATE TABLE IF NOT EXISTS budget_alerts (
    month      TEXT NOT NULL,                -- 'YYYY-MM'
    category   TEXT NOT NULL,
    level      INTEGER NOT NULL,             -- 80 | 100 (Prozent-Schwelle)
    PRIMARY KEY (month, category, level)
);
CREATE TABLE IF NOT EXISTS savings_goals (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    title      TEXT NOT NULL,
    target     REAL NOT NULL,
    saved      REAL NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS incomes (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    created_ts REAL NOT NULL,
    amount     REAL NOT NULL,
    source     TEXT,                         -- 'manuell' | 'hook' | ...
    note       TEXT
);
CREATE TABLE IF NOT EXISTS networth_snapshots (
    day            TEXT PRIMARY KEY,         -- 'YYYY-MM-DD'
    accounts_total REAL NOT NULL,
    depot_total    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS synced_events (
    uid        TEXT PRIMARY KEY,            -- UID aus dem Quell-Kalender (Luma)
    source     TEXT NOT NULL DEFAULT 'luma',
    title      TEXT NOT NULL,
    start_iso  TEXT NOT NULL,               -- 'YYYY-MM-DDTHH:MM' lokale Zeit
    created_ts REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS parcels (
    id           INTEGER PRIMARY KEY AUTOINCREMENT,
    tracking     TEXT NOT NULL UNIQUE,       -- Sendungsnummer
    carrier      TEXT NOT NULL,              -- 'dhl' | 'hermes' | 'dpd' | ...
    status       TEXT NOT NULL,              -- 'unterwegs' | 'zustellversuch' | 'abholbereit' | 'zugestellt'
    merchant     TEXT,                       -- Absender/Shop, falls erkennbar
    created_ts   REAL NOT NULL,
    updated_ts   REAL NOT NULL,
    delivered_ts REAL
);
"""

# Nachträglich ergänzte Spalten — ALTER TABLE ist idempotent über den Fehler.
_MIGRATIONS = [
    "ALTER TABLE todos ADD COLUMN category TEXT",
    "ALTER TABLE tasks ADD COLUMN category TEXT",
    "ALTER TABLE expenses ADD COLUMN category TEXT",
]


def _connect(db_path: Path) -> sqlite3.Connection:
    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.executescript(_SCHEMA)
    for stmt in _MIGRATIONS:
        try:
            conn.execute(stmt)
        except sqlite3.OperationalError:
            pass  # Spalte existiert schon
    conn.row_factory = sqlite3.Row
    return conn


# -------------------------------------------------------------- Kategorien
# To-dos, Tasks und Ausgaben werden automatisch einsortiert (Stichwort-Match),
# im Dashboard aber jederzeit manuell umsortierbar.

CATEGORIES = ["Allgemeines", "NTA", "Emil", "Schule", "Beacon", "Blackjack",
              "Portfolio", "Finanzen", "Privat"]

_CATEGORY_KEYWORDS: dict[str, list[str]] = {
    "NTA": ["nta", "lrs", "legasthenie", "lernapp", "lern-app", "warteliste"],
    "Emil": ["emil", "whatsapp", "telegram", "agent", "openwa", "briefing"],
    "Schule": ["schule", "abi", "klausur", "hausauf", "unterricht", "lehrer",
               "mathe", "referat", "prüfung", "lernen für"],
    "Beacon": ["beacon", "blackout"],
    "Blackjack": ["blackjack"],
    "Portfolio": ["portfolio", "ellen", "maincharacter"],
    "Finanzen": ["rechnung", "steuer", "bank", "überweisung", "budget",
                 "finanz", "depot", "aktie"],
    "Privat": ["arzt", "geschenk", "geburtstag", "familie", "wäsche", "putzen",
               "einkaufen", "friseur", "sport", "gym", "training"],
}

EXPENSE_CATEGORIES = ["Lebensmittel", "Restaurants & Cafés", "Auto & Transport",
                      "Abos & Digital", "Shopping", "Freizeit", "Sonstiges"]

# Reihenfolge zählt: erste Kategorie mit Treffer gewinnt (z.B. „Uber Eats" →
# Restaurants, bevor „uber" bei Auto & Transport zieht).
_EXPENSE_KEYWORDS: dict[str, list[str]] = {
    "Lebensmittel": ["rewe", "edeka", "lidl", "aldi", "netto", "penny", "kaufland",
                     "norma", "nahkauf", "alnatura", "bio company", "denns", "spar",
                     "supermarkt", "bäcker", "backer", "getränke", "getraenke",
                     "lebensmittel"],
    "Restaurants & Cafés": ["restaurant", "pizza", "döner", "doner", "burger",
                            "mcdonald", "kfc", "subway", "sushi", "imbiss",
                            "lieferando", "wolt", "uber eats", "cafe", "café",
                            "coffee", "espresso", "starbucks", "eis", " bar ",
                            "essen"],
    "Auto & Transport": ["sprint", "shell", "aral", "esso", "agip", "orlen", "hem",
                         " jet ", "tank", "werkstatt", "tüv", "dekra", "autowäsche",
                         "waschstr", "parkhaus", "parken", "easypark", "auto",
                         "bvg", "bahn", "uber", "bolt", "lime", " tier ", "taxi",
                         "flixbus", "flixtrain", "mvg", "hvv", "vbb"],
    "Abos & Digital": ["netflix", "spotify", "apple.com", "icloud", "apple services",
                       "openai", "anthropic", "chatgpt", "github", "vercel", "adobe",
                       "prime", "disney", "youtube", "google one", "notion", "figma",
                       "domain", "hosting", "hetzner", "telekom", "vodafone", "o2 "],
    "Shopping": ["amazon", "zalando", "h&m", "zara", "uniqlo", "media markt",
                 "saturn", "dm ", "rossmann", "ikea", "action", "tedi", "shein",
                 "about you", "nike", "adidas"],
    "Freizeit": ["kino", "fitness", "gym", "urban sports", "event", "ticket",
                 "eventim", "konzert", "festival", "club", "steam", "playstation",
                 "nintendo"],
}


def _match_category(text: str, keywords: dict[str, list[str]], fallback: str) -> str:
    t = f" {(text or '').lower()} "
    for cat, words in keywords.items():
        if any(w in t for w in words):
            return cat
    return fallback


def auto_category(text: str) -> str:
    """Projekt-Kategorie für To-dos/Tasks aus dem Text raten."""
    return _match_category(text, _CATEGORY_KEYWORDS, "Allgemeines")


def recategorize_items(db_path: Path) -> int:
    """Alle To-dos und Tasks neu zuordnen, deren Kategorie fehlt oder nicht mehr
    existiert (inkl. Alt-Wert 'Sonstiges'). Gültige, konkrete Kategorien bleiben."""
    changed = 0
    with _connect(db_path) as conn:
        for table, cols in (("todos", "text AS t, '' AS w, 'task' AS kind"),
                            ("tasks", "title AS t, COALESCE(why,'') AS w, kind")):
            rows = conn.execute(f"SELECT id, {cols}, category FROM {table}").fetchall()
            for r in rows:
                if r["kind"] == "event":
                    # Events tragen keine Projekt-Kategorie (leben im Kalender-Tab)
                    if r["category"] is not None:
                        conn.execute(f"UPDATE {table} SET category = NULL WHERE id = ?", (r["id"],))
                        changed += 1
                    continue
                if r["category"] in CATEGORIES and r["category"] != "Allgemeines":
                    continue
                new = auto_category(f"{r['t']} {r['w']}")
                if new != r["category"]:
                    conn.execute(f"UPDATE {table} SET category = ? WHERE id = ?", (new, r["id"]))
                    changed += 1
    return changed


def auto_expense_category(merchant: str | None, note: str | None = None) -> str:
    """Ausgaben-Kategorie aus Händler + Notiz raten."""
    return _match_category(f"{merchant or ''} {note or ''}", _EXPENSE_KEYWORDS, "Sonstiges")


# ------------------------------------------------------------------- To-dos

def add_todo(db_path: Path, text: str, category: str | None = None) -> int:
    with _connect(db_path) as conn:
        # Duplikat-Schutz: gleicher Text bereits offen -> kein zweiter Eintrag
        row = conn.execute(
            "SELECT id FROM todos WHERE done = 0 AND lower(trim(text)) = lower(trim(?))",
            (text,),
        ).fetchone()
        if row:
            return row["id"]
        cur = conn.execute(
            "INSERT INTO todos (created_ts, text, category) VALUES (?, ?, ?)",
            (time.time(), text, category or auto_category(text)),
        )
        return cur.lastrowid


def update_todo(db_path: Path, todo_id: int, text: str | None = None,
                category: str | None = None) -> bool:
    """Text und/oder Kategorie eines To-dos ändern."""
    with _connect(db_path) as conn:
        ok = False
        if text is not None and text.strip():
            ok = conn.execute("UPDATE todos SET text = ? WHERE id = ?",
                              (text.strip(), todo_id)).rowcount > 0 or ok
        if category in CATEGORIES:
            ok = conn.execute("UPDATE todos SET category = ? WHERE id = ?",
                              (category, todo_id)).rowcount > 0 or ok
        return ok


def set_todo_category(db_path: Path, todo_id: int, category: str) -> bool:
    if category not in CATEGORIES:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute("UPDATE todos SET category = ? WHERE id = ?", (category, todo_id))
        return cur.rowcount > 0


def list_todos(db_path: Path, include_done: bool = False) -> list[dict]:
    q = "SELECT * FROM todos" + ("" if include_done else " WHERE done = 0") + " ORDER BY id"
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(q).fetchall()]


def complete_todo(db_path: Path, todo_id: int) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE todos SET done = 1, done_ts = ? WHERE id = ? AND done = 0",
            (time.time(), todo_id),
        )
        return cur.rowcount > 0


def reopen_todo(db_path: Path, todo_id: int) -> bool:
    """Versehentlich abgehaktes To-do wieder öffnen."""
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE todos SET done = 0, done_ts = NULL WHERE id = ? AND done = 1",
            (todo_id,),
        )
        return cur.rowcount > 0


# ------------------------------------------------------------------ Notizen

def add_note(db_path: Path, text: str, kind: str = "notiz") -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO notes (created_ts, kind, text) VALUES (?, ?, ?)",
            (time.time(), kind, text),
        )
        return cur.lastrowid


def list_notes(db_path: Path, limit: int = 20) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM notes ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
        return [dict(r) for r in rows]


# ------------------------------------------------------- Erinnerungen

def add_reminder(db_path: Path, text: str, due_ts: float) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO reminders (created_ts, due_ts, text) VALUES (?, ?, ?)",
            (time.time(), due_ts, text),
        )
        return cur.lastrowid


def list_reminders(db_path: Path, pending_only: bool = True) -> list[dict]:
    q = "SELECT * FROM reminders" + (" WHERE sent = 0" if pending_only else "") + " ORDER BY due_ts"
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(q).fetchall()]


def due_reminders(db_path: Path, now_ts: float) -> list[dict]:
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT * FROM reminders WHERE sent = 0 AND due_ts <= ? ORDER BY due_ts",
            (now_ts,),
        ).fetchall()
        return [dict(r) for r in rows]


def mark_reminder_sent(db_path: Path, reminder_id: int) -> None:
    with _connect(db_path) as conn:
        conn.execute("UPDATE reminders SET sent = 1 WHERE id = ?", (reminder_id,))


# ------------------------------------------------------------------- Tasks
# Vorschläge des Managers ("das solltest du als Nächstes tun") — getrennt von
# To-dos: To-dos legt der Nutzer an, Tasks schlägt die KI vor.

def add_task(
    db_path: Path,
    title: str,
    why: str | None = None,
    kind: str = "task",
    url: str | None = None,
    source: str | None = None,
    category: str | None = None,
) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO tasks (created_ts, kind, title, why, url, source, category)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            # Events bekommen keine Projekt-Kategorie — sie leben im Kalender-Tab
            (time.time(), kind, title, why, url, source,
             category or (auto_category(f"{title} {why or ''}") if kind == "task" else None)),
        )
        return cur.lastrowid


def update_task(db_path: Path, task_id: int, title: str | None = None,
                category: str | None = None) -> bool:
    """Titel und/oder Kategorie eines Tasks ändern."""
    with _connect(db_path) as conn:
        ok = False
        if title is not None and title.strip():
            ok = conn.execute("UPDATE tasks SET title = ? WHERE id = ?",
                              (title.strip(), task_id)).rowcount > 0 or ok
        if category in CATEGORIES:
            ok = conn.execute("UPDATE tasks SET category = ? WHERE id = ?",
                              (category, task_id)).rowcount > 0 or ok
        return ok


def set_task_category(db_path: Path, task_id: int, category: str) -> bool:
    if category not in CATEGORIES:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute("UPDATE tasks SET category = ? WHERE id = ?", (category, task_id))
        return cur.rowcount > 0


def list_tasks(db_path: Path, status: str | None = "open") -> list[dict]:
    q, args = "SELECT * FROM tasks", ()
    if status:
        q, args = q + " WHERE status = ?", (status,)
    q += " ORDER BY id DESC"
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(q, args).fetchall()]


def set_task_status(db_path: Path, task_id: int, status: str) -> bool:
    if status not in ("open", "done", "dismissed"):
        return False
    with _connect(db_path) as conn:
        cur = conn.execute("UPDATE tasks SET status = ? WHERE id = ?", (status, task_id))
        return cur.rowcount > 0


# ----------------------------------------------------------------- Warteliste

def add_waitlist(db_path: Path, email: str, tier: str | None = None) -> bool:
    """E-Mail auf die Produkt-Warteliste. False = stand schon drauf."""
    try:
        with _connect(db_path) as conn:
            conn.execute(
                "INSERT INTO waitlist (created_ts, email, tier) VALUES (?, ?, ?)",
                (time.time(), email, tier),
            )
        return True
    except sqlite3.IntegrityError:
        return False


def waitlist_count(db_path: Path) -> int:
    with _connect(db_path) as conn:
        return conn.execute("SELECT COUNT(*) FROM waitlist").fetchone()[0]


# ----------------------------------------------------------------- Rechnungen

def add_invoice(
    db_path: Path,
    vendor: str,
    amount: float | None = None,
    currency: str = "EUR",
    due_date: str | None = None,
    note: str | None = None,
) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO invoices (created_ts, vendor, amount, currency, due_date, note)"
            " VALUES (?, ?, ?, ?, ?, ?)",
            (time.time(), vendor, amount, currency, due_date, note),
        )
        return cur.lastrowid


def list_invoices(db_path: Path, open_only: bool = True) -> list[dict]:
    q = "SELECT * FROM invoices" + (" WHERE paid = 0" if open_only else "") + " ORDER BY due_date IS NULL, due_date"
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(q).fetchall()]


def mark_invoice_paid(db_path: Path, invoice_id: int) -> bool:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE invoices SET paid = 1 WHERE id = ? AND paid = 0", (invoice_id,)
        )
        return cur.rowcount > 0


# --------------------------------------------------- Ausgaben (Apple Pay)

def add_expense(
    db_path: Path, amount: float, currency: str = "EUR",
    merchant: str | None = None, source: str = "apple-pay", note: str | None = None,
    category: str | None = None,
) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO expenses (created_ts, amount, currency, merchant, source, note, category)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            (time.time(), amount, currency, merchant, source, note,
             category or auto_expense_category(merchant, note)),
        )
        return cur.lastrowid


def list_expenses(db_path: Path, days: int = 30) -> list[dict]:
    """Ausgaben der letzten `days` Tage, neueste zuerst."""
    since = time.time() - days * 86400
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM expenses WHERE created_ts >= ? ORDER BY created_ts DESC",
            (since,),
        ).fetchall()]


def expense_details(db_path: Path, expense_id: int) -> dict | None:
    """Eine Ausgabe + Gesamtstatistik zum selben Händler (fürs Detail-Popup)."""
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM expenses WHERE id = ?", (expense_id,)).fetchone()
        if not row:
            return None
        out = dict(row)
        merchant = (row["merchant"] or "").strip()
        out["merchant_total"] = out["merchant_count"] = out["merchant_month"] = None
        if merchant:
            agg = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) AS total, COUNT(*) AS n FROM expenses"
                " WHERE lower(trim(merchant)) = lower(trim(?))", (merchant,)).fetchone()
            out["merchant_total"] = agg["total"]
            out["merchant_count"] = agg["n"]
            out["merchant_month"] = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses"
                " WHERE lower(trim(merchant)) = lower(trim(?))"
                " AND strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
                "   = strftime('%Y-%m', 'now', 'localtime')", (merchant,)).fetchone()[0]
        return out


def update_expense(db_path: Path, expense_id: int, merchant: str | None = None,
                   note: str | None = None, category: str | None = None) -> bool:
    """Felder einer Ausgabe ändern — None lässt das jeweilige Feld unangetastet."""
    with _connect(db_path) as conn:
        ok = False
        if merchant is not None:
            ok = conn.execute("UPDATE expenses SET merchant = ? WHERE id = ?",
                              (merchant.strip() or None, expense_id)).rowcount > 0 or ok
        if note is not None:
            ok = conn.execute("UPDATE expenses SET note = ? WHERE id = ?",
                              (note.strip() or None, expense_id)).rowcount > 0 or ok
        if category is not None and category in EXPENSE_CATEGORIES:
            ok = conn.execute("UPDATE expenses SET category = ? WHERE id = ?",
                              (category, expense_id)).rowcount > 0 or ok
        return ok


def recategorize_expenses(db_path: Path) -> int:
    """Alle Ausgaben neu einsortieren, deren Kategorie fehlt oder nicht mehr
    existiert (z.B. nach Umbenennung der Kategorien). Manuell gesetzte, noch
    gültige Kategorien bleiben unangetastet."""
    changed = 0
    with _connect(db_path) as conn:
        rows = conn.execute("SELECT id, merchant, note, category FROM expenses").fetchall()
        for r in rows:
            if r["category"] in EXPENSE_CATEGORIES and r["category"] != "Sonstiges":
                continue
            new = auto_expense_category(r["merchant"], r["note"])
            if new != r["category"]:
                conn.execute("UPDATE expenses SET category = ? WHERE id = ?", (new, r["id"]))
                changed += 1
    return changed


def set_expense_category(db_path: Path, expense_id: int, category: str) -> bool:
    if category not in EXPENSE_CATEGORIES:
        return False
    with _connect(db_path) as conn:
        cur = conn.execute(
            "UPDATE expenses SET category = ? WHERE id = ?", (category, expense_id))
        return cur.rowcount > 0


# -------------------------------------------------------- Budgets (Monat)

def set_budget(db_path: Path, category: str, amount: float) -> bool:
    """Monatslimit setzen; amount <= 0 löscht das Budget."""
    if category not in EXPENSE_CATEGORIES:
        return False
    with _connect(db_path) as conn:
        if amount <= 0:
            conn.execute("DELETE FROM budgets WHERE category = ?", (category,))
        else:
            conn.execute(
                "INSERT INTO budgets (category, amount) VALUES (?, ?)"
                " ON CONFLICT(category) DO UPDATE SET amount = excluded.amount",
                (category, amount),
            )
        return True


def list_budgets(db_path: Path) -> list[dict]:
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM budgets ORDER BY category").fetchall()]


def month_spent_by_category(db_path: Path) -> dict[str, float]:
    """Ausgaben des laufenden Monats je Kategorie."""
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT COALESCE(category, 'Sonstiges') AS c, SUM(amount) AS s FROM expenses"
            " WHERE strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
            "     = strftime('%Y-%m', 'now', 'localtime') GROUP BY c"
        ).fetchall()
        return {r["c"]: r["s"] for r in rows}


def check_budget_alerts(db_path: Path) -> list[dict]:
    """Neue Budget-Überschreitungen (80 %/100 %) seit dem letzten Check.

    Gibt zu sendende Warnungen zurück und merkt sie sich, damit jede Schwelle
    pro Kategorie und Monat nur einmal gemeldet wird.
    """
    month = time.strftime("%Y-%m")
    spent = month_spent_by_category(db_path)
    alerts = []
    with _connect(db_path) as conn:
        for b in conn.execute("SELECT * FROM budgets").fetchall():
            used = spent.get(b["category"], 0.0)
            for level in (100, 80):
                if used < b["amount"] * level / 100:
                    continue
                cur = conn.execute(
                    "INSERT OR IGNORE INTO budget_alerts (month, category, level)"
                    " VALUES (?, ?, ?)", (month, b["category"], level))
                if cur.rowcount:
                    alerts.append({"category": b["category"], "level": level,
                                   "spent": used, "budget": b["amount"]})
                break  # 100 % impliziert 80 % — nicht doppelt melden
    return alerts


# ------------------------------------------------------ Abo-Radar & Insights

def detect_subscriptions(db_path: Path, days: int = 150) -> list[dict]:
    """Wiederkehrende Zahlungen erkennen: gleicher Händler, ähnlicher Betrag,
    ungefähr monatlicher (oder wöchentlicher) Rhythmus."""
    since = time.time() - days * 86400
    with _connect(db_path) as conn:
        rows = conn.execute(
            "SELECT lower(trim(merchant)) AS m, merchant, amount, created_ts FROM expenses"
            " WHERE merchant IS NOT NULL AND created_ts >= ? ORDER BY m, created_ts",
            (since,),
        ).fetchall()
    by_merchant: dict[str, list] = {}
    for r in rows:
        by_merchant.setdefault(r["m"], []).append(r)
    subs = []
    for entries in by_merchant.values():
        if len(entries) < 2:
            continue
        amounts = [e["amount"] for e in entries]
        avg = sum(amounts) / len(amounts)
        if max(amounts) - min(amounts) > max(2.0, avg * 0.25):
            continue  # Beträge zu unterschiedlich -> kein Abo
        gaps = [(entries[i + 1]["created_ts"] - entries[i]["created_ts"]) / 86400
                for i in range(len(entries) - 1)]
        mean_gap = sum(gaps) / len(gaps)
        if 5.5 <= mean_gap <= 8.5:
            rhythm, monthly = "wöchentlich", avg * 4.33
        elif 24 <= mean_gap <= 38:
            rhythm, monthly = "monatlich", avg
        else:
            continue
        last = entries[-1]["created_ts"]
        subs.append({
            "merchant": entries[-1]["merchant"], "amount": round(avg, 2),
            "rhythm": rhythm, "monthly": round(monthly, 2), "count": len(entries),
            "last_ts": last, "next_ts": last + mean_gap * 86400,
        })
    subs.sort(key=lambda s: -s["monthly"])
    return subs


# ------------------------------------------------------------- Einnahmen

def add_income(db_path: Path, amount: float, source: str = "manuell",
               note: str | None = None) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO incomes (created_ts, amount, source, note) VALUES (?, ?, ?, ?)",
            (time.time(), amount, source, note),
        )
        return cur.lastrowid


def month_income(db_path: Path) -> float:
    with _connect(db_path) as conn:
        return conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM incomes"
            " WHERE strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
            "     = strftime('%Y-%m', 'now', 'localtime')"
        ).fetchone()[0]


# ------------------------------------------------------------- Sparziele

def add_goal(db_path: Path, title: str, target: float, saved: float = 0.0) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO savings_goals (created_ts, title, target, saved)"
            " VALUES (?, ?, ?, ?)", (time.time(), title, target, saved))
        return cur.lastrowid


def list_goals(db_path: Path) -> list[dict]:
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM savings_goals ORDER BY id").fetchall()]


def update_goal(db_path: Path, goal_id: int, saved: float | None = None,
                add: float | None = None) -> bool:
    with _connect(db_path) as conn:
        if add is not None:
            cur = conn.execute(
                "UPDATE savings_goals SET saved = MAX(0, saved + ?) WHERE id = ?",
                (add, goal_id))
        elif saved is not None:
            cur = conn.execute(
                "UPDATE savings_goals SET saved = MAX(0, ?) WHERE id = ?",
                (saved, goal_id))
        else:
            return False
        return cur.rowcount > 0


def delete_goal(db_path: Path, goal_id: int) -> bool:
    with _connect(db_path) as conn:
        return conn.execute(
            "DELETE FROM savings_goals WHERE id = ?", (goal_id,)).rowcount > 0


# ------------------------------------------------- Vermögens-Snapshots

def snapshot_networth(db_path: Path, accounts_total: float, depot_total: float) -> None:
    """Tages-Snapshot fürs Vermögensverlauf-Chart (überschreibt den heutigen)."""
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO networth_snapshots (day, accounts_total, depot_total)"
            " VALUES (date('now', 'localtime'), ?, ?)"
            " ON CONFLICT(day) DO UPDATE SET accounts_total = excluded.accounts_total,"
            " depot_total = excluded.depot_total",
            (accounts_total, depot_total),
        )


def list_networth(db_path: Path, days: int = 365) -> list[dict]:
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM networth_snapshots"
            " WHERE day >= date('now', 'localtime', ?) ORDER BY day",
            (f"-{days} days",),
        ).fetchall()]


# ------------------------------------------------- Konten, Wallets & Depot

def add_account(db_path: Path, name: str, kind: str = "konto",
                balance: float = 0.0, currency: str = "EUR") -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO accounts (created_ts, name, kind, balance, currency)"
            " VALUES (?, ?, ?, ?, ?)",
            (time.time(), name, kind, balance, currency),
        )
        return cur.lastrowid


def list_accounts(db_path: Path) -> list[dict]:
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM accounts ORDER BY id").fetchall()]


def update_account(db_path: Path, account_id: int,
                   balance: float | None = None, name: str | None = None) -> bool:
    with _connect(db_path) as conn:
        ok = False
        if balance is not None:
            ok = conn.execute("UPDATE accounts SET balance = ? WHERE id = ?",
                              (balance, account_id)).rowcount > 0 or ok
        if name:
            ok = conn.execute("UPDATE accounts SET name = ? WHERE id = ?",
                              (name, account_id)).rowcount > 0 or ok
        return ok


def delete_account(db_path: Path, account_id: int) -> bool:
    with _connect(db_path) as conn:
        return conn.execute("DELETE FROM accounts WHERE id = ?", (account_id,)).rowcount > 0


def add_holding(db_path: Path, symbol: str, quantity: float,
                buy_price: float | None = None) -> int:
    with _connect(db_path) as conn:
        cur = conn.execute(
            "INSERT INTO holdings (created_ts, symbol, quantity, buy_price)"
            " VALUES (?, ?, ?, ?)",
            (time.time(), symbol.strip().upper(), quantity, buy_price),
        )
        return cur.lastrowid


def list_holdings(db_path: Path) -> list[dict]:
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(
            "SELECT * FROM holdings ORDER BY id").fetchall()]


def delete_holding(db_path: Path, holding_id: int) -> bool:
    with _connect(db_path) as conn:
        return conn.execute("DELETE FROM holdings WHERE id = ?", (holding_id,)).rowcount > 0


# ------------------------------------------------------------------- Pakete
# Der E-Mail-Wächter erkennt Sendungsnummern in Versandmails; hier wird pro
# Nummer der zuletzt bekannte Status gehalten, damit Emil nur bei echten
# Änderungen eine Nachricht schickt.

def upsert_parcel(db_path: Path, tracking: str, carrier: str, status: str,
                  merchant: str | None = None) -> str | None:
    """Paket anlegen oder Status ändern.

    Rückgabe: 'neu' beim ersten Auftauchen, 'update' bei Statuswechsel,
    None wenn sich nichts geändert hat (dann bleibt der Nutzer ungestört).
    """
    now = time.time()
    delivered = now if status == "zugestellt" else None
    with _connect(db_path) as conn:
        row = conn.execute("SELECT status, merchant FROM parcels WHERE tracking = ?",
                           (tracking,)).fetchone()
        if row is None:
            conn.execute(
                "INSERT INTO parcels (tracking, carrier, status, merchant, created_ts,"
                " updated_ts, delivered_ts) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (tracking, carrier, status, merchant, now, now, delivered),
            )
            return "neu"
        if row["status"] == status:
            if merchant and not row["merchant"]:
                conn.execute("UPDATE parcels SET merchant = ? WHERE tracking = ?",
                             (merchant, tracking))
            return None
        conn.execute(
            "UPDATE parcels SET status = ?, updated_ts = ?, delivered_ts = COALESCE(?, delivered_ts),"
            " merchant = COALESCE(merchant, ?) WHERE tracking = ?",
            (status, now, delivered, merchant, tracking),
        )
        return "update"


def list_parcels(db_path: Path, open_only: bool = True, days: int = 14) -> list[dict]:
    """Pakete, neueste zuerst. open_only lässt zugestellte weg."""
    q = "SELECT * FROM parcels WHERE created_ts >= ?"
    args: tuple = (time.time() - days * 86400,)
    if open_only:
        q += " AND status != 'zugestellt'"
    q += " ORDER BY updated_ts DESC"
    with _connect(db_path) as conn:
        return [dict(r) for r in conn.execute(q, args).fetchall()]


def delete_parcel(db_path: Path, parcel_id: int) -> bool:
    with _connect(db_path) as conn:
        return conn.execute("DELETE FROM parcels WHERE id = ?", (parcel_id,)).rowcount > 0


# ------------------------------------------------- Übernommene Fremd-Termine
# Merkt sich, welche Events (Luma) schon im Kalender stehen. Der Duplikatschutz
# in calendar_caldav greift nur bei exakt gleichem Titel UND gleicher Startzeit;
# verschiebt der Gastgeber das Event, bräuchte es sonst einen zweiten Eintrag.

def synced_event(db_path: Path, uid: str) -> dict | None:
    with _connect(db_path) as conn:
        row = conn.execute("SELECT * FROM synced_events WHERE uid = ?", (uid,)).fetchone()
        return dict(row) if row else None


def mark_synced(db_path: Path, uid: str, title: str, start_iso: str,
                source: str = "luma") -> None:
    with _connect(db_path) as conn:
        conn.execute(
            "INSERT INTO synced_events (uid, source, title, start_iso, created_ts)"
            " VALUES (?, ?, ?, ?, ?)"
            " ON CONFLICT(uid) DO UPDATE SET title = excluded.title,"
            " start_iso = excluded.start_iso",
            (uid, source, title, start_iso, time.time()),
        )

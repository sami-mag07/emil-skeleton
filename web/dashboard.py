"""Web-Dashboard: Statistiken, Tasks, To-dos, Workflows und Einstellungen.

Der Chat-Verlauf wird bewusst NICHT angezeigt — den sieht der Nutzer im Messenger selbst.

Zwei Betriebsarten:
1. Zusammen mit dem Bot    -> main.py startet das Dashboard automatisch mit.
2. Standalone (ohne Token) -> .venv/bin/python -m web.dashboard
"""

from __future__ import annotations

import asyncio
import hmac
import logging
import os
import secrets
from pathlib import Path

from aiohttp import web
from dotenv import load_dotenv

import json
import re
import sqlite3
import time
import urllib.parse
import urllib.request

from core import settings as runtime_settings
from core.config import DEFAULT_MODELS, Config, ConfigError, load_config
from db import store

logger = logging.getLogger(__name__)

STATIC_DIR = Path(__file__).parent / "static"
DEFAULT_PORT = 8300


def _db_path(config: Config | None) -> Path:
    if config is not None:
        return config.db_path
    return Path(os.getenv("DB_PATH", "data/assistant.db"))


def _is_set(name: str, placeholder_prefix: str | None = None) -> bool:
    value = os.getenv(name, "").strip()
    if not value:
        return False
    if placeholder_prefix and value.startswith(placeholder_prefix):
        return False
    return True


def permission_status(mode: str) -> dict:
    """Welche Zugangsdaten sind gesetzt, welche fehlen noch? (Keine Secrets im Output!)"""
    permissions = [
        {
            "label": "WhatsApp (OpenWA-Gateway)",
            "env": "OPENWA_BASE_URL",
            "ok": _is_set("OPENWA_BASE_URL") and _is_set("WHATSAPP_ALLOWED_NUMBER"),
            "step": "Schritt 7 – WhatsApp",
            "hint": "OPENWA_BASE_URL, OPENWA_API_KEY, WHATSAPP_SESSION und "
                    "WHATSAPP_ALLOWED_NUMBER in die .env eintragen.",
        },
        # Telegram bleibt technisches Rückgrat, wird aber bewusst NICHT mehr
        # in der Oberfläche gezeigt — Fokus liegt auf WhatsApp.
        {
            "label": "OpenAI API-Key",
            "env": "OPENAI_API_KEY",
            "ok": _is_set("OPENAI_API_KEY"),
            "step": "Schritt 2 – OpenAI",
            "hint": "platform.openai.com/api-keys → neuen Key erzeugen.",
        },
        {
            "label": "Obsidian-Vault",
            "env": "OBSIDIAN_VAULT_PATH",
            "ok": bool(os.getenv("OBSIDIAN_VAULT_PATH", "").strip())
            and Path(os.getenv("OBSIDIAN_VAULT_PATH", "")).exists(),
            "step": "Schritt 6 – Obsidian",
            "hint": "Pfad zum Vault in die .env eintragen.",
        },
        {
            "label": "Kalender (CalDAV)",
            "env": "CALDAV_APP_PASSWORD",
            "ok": _is_set("CALDAV_APP_PASSWORD"),
            "step": "Schritt 4 – Kalender",
            "hint": "account.apple.com → App-spezifische Passwörter → neues Passwort.",
        },
        {
            "label": "Erstes Mail-Konto (IMAP)",
            "env": "GMAIL_APP_PASSWORD",
            "ok": _is_set("GMAIL_APP_PASSWORD"),
            "step": "Schritt 5 – E-Mail",
            "hint": "2FA aktivieren, dann myaccount.google.com/apppasswords.",
        },
        {
            "label": "Zweites Mail-Konto (IMAP)",
            "env": "WEBDE_APP_PASSWORD",
            "ok": _is_set("WEBDE_APP_PASSWORD"),
            "step": "Schritt 5 – E-Mail",
            "hint": "Web.de-Einstellungen → POP3/IMAP aktivieren → App-Passwort anlegen.",
        },
    ]
    return {
        "mode": mode,
        # Nur der Anzeigename für die Begrüßung im Dashboard, kein Secret.
        "owner_name": os.getenv("OWNER_NAME", "").strip(),
        "mock_llm": os.getenv("MOCK_LLM", "false").strip().lower() in ("1", "true", "yes", "on"),
        "orchestrator_model": os.getenv("ORCHESTRATOR_MODEL") or DEFAULT_MODELS["orchestrator"],
        "agent_model": os.getenv("AGENT_MODEL") or DEFAULT_MODELS["agent"],
        "permissions": permissions,
    }


# ------------------------------------------------------------------ Handler

async def handle_index(request: web.Request) -> web.FileResponse:
    """Das eigentliche Dashboard, erreichbar unter / und /app, Login-geschützt.

    no-store: sonst zeigt der Browser nach einem Deploy noch die alte Oberfläche.
    """
    return web.FileResponse(STATIC_DIR / "index.html",
                            headers={"Cache-Control": "no-store, must-revalidate"})


async def handle_status(request: web.Request) -> web.Response:
    return web.json_response(permission_status(request.app["mode"]))


async def handle_settings_get(request: web.Request) -> web.Response:
    return web.json_response(runtime_settings.load(request.app["config"]))


async def handle_settings_post(request: web.Request) -> web.Response:
    """Einstellungen speichern — gelten ab der nächsten Nachricht, alle Kanäle."""
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Ungültiges JSON"}, status=400)
    saved = await asyncio.to_thread(runtime_settings.save, data, request.app["config"])
    return web.json_response(saved)


async def handle_briefing_preview(request: web.Request) -> web.Response:
    """Briefing mit den gerade eingestellten Werten bauen, ohne es zu verschicken.

    Der Body ist optional: was drinsteht, überschreibt die gespeicherten
    Einstellungen, so sieht der Nutzer das Ergebnis schon vor dem Speichern.
    Läuft auf Beispieldaten, damit ein Blick in die Einstellungen keine
    Kalender- und Postfach-Abfragen auslöst.
    """
    from core import briefing

    config = request.app["config"]
    try:
        data = await request.json()
    except Exception:
        data = {}
    s = runtime_settings.load(config)
    if isinstance(data, dict):
        s = {**s, **runtime_settings.validate(data)}
    try:
        text = await asyncio.to_thread(
            briefing.build_briefing, config, s, briefing.sample_data(config))
    except Exception:
        logger.exception("Briefing-Vorschau fehlgeschlagen")
        return web.json_response({"error": "Vorschau fehlgeschlagen"}, status=500)
    return web.json_response({"text": text})


async def handle_luma_sync(request: web.Request) -> web.Response:
    """Manueller Abgleich aus dem Dashboard („Jetzt abgleichen")."""
    from core import eventsync

    config = request.app["config"]
    if config is None:
        return web.json_response({"error": "Keine Konfiguration geladen"}, status=400)
    result = await asyncio.to_thread(eventsync.sync, config)
    return web.json_response(result)


async def handle_luma_status(request: web.Request) -> web.Response:
    """Ist die Anmeldung einsatzbereit? (Cookie steckt in der .env, nie im JSON)"""
    return web.json_response({"cookie_gesetzt": bool(os.getenv("LUMA_SESSION_COOKIE", "").strip())})



async def handle_check(request: web.Request) -> web.Response:
    """Eine Anbindung wirklich anfragen und in Klartext antworten."""
    from core import health

    config = request.app["config"]
    if config is None:
        return web.json_response({"ok": False, "text": "Keine Konfiguration geladen"})
    result = await asyncio.to_thread(health.check, config, request.match_info["tool"])
    return web.json_response(result)


async def handle_check_all(request: web.Request) -> web.Response:
    """Alle Anbindungen nacheinander prüfen (dauert ein paar Sekunden)."""
    from core import health

    config = request.app["config"]
    if config is None:
        return web.json_response({})

    def alle() -> dict:
        return {tool: health.check(config, tool) for tool in health.TOOLS}

    return web.json_response(await asyncio.to_thread(alle))


async def handle_hook_info(request: web.Request) -> web.Response:
    """Adresse für den iPhone-Kurzbefehl (Apple Pay). Ohne den Schlüssel selbst."""
    base = os.getenv("PUBLIC_BASE_URL", "").strip().rstrip("/")
    if not base:
        host = request.headers.get("X-Forwarded-Host") or request.host
        proto = request.headers.get("X-Forwarded-Proto", "http")
        base = f"{proto}://{host}"
    return web.json_response({
        "url": f"{base}/api/hooks/expense",
        "secret_gesetzt": bool(os.getenv("EXPENSE_HOOK_SECRET", "").strip()),
    })



# ------------------------------------------------------------------- Pakete

async def handle_parcels_get(request: web.Request) -> web.Response:
    """Pakete, die gerade unterwegs sind, inklusive Verfolgungs-Link."""
    from core import parcels as parcel_lib

    rows = await asyncio.to_thread(store.list_parcels, request.app["db_path"])
    return web.json_response({"parcels": [
        {**p,
         "carrier_name": parcel_lib.carrier_name(p["carrier"]),
         "status_text": parcel_lib.STATUS_TEXT.get(p["status"], p["status"]),
         "url": parcel_lib.tracking_url(p["carrier"], p["tracking"])}
        for p in rows
    ]})


async def handle_parcel_delete(request: web.Request) -> web.Response:
    ok = await asyncio.to_thread(store.delete_parcel, request.app["db_path"],
                                 int(request.match_info["id"]))
    return web.json_response({"ok": ok})



# ------------------------------------------------------------ To-dos & Tasks

async def handle_todos_get(request: web.Request) -> web.Response:
    todos = await asyncio.to_thread(store.list_todos, request.app["db_path"], True)
    return web.json_response({"todos": todos})


async def handle_todos_post(request: web.Request) -> web.Response:
    data = await request.json()
    text = (data.get("text") or "").strip()
    if not text:
        return web.json_response({"error": "Leerer Text"}, status=400)
    category = str(data.get("category") or "").strip() or None
    if category and category not in store.CATEGORIES:
        category = None  # unbekannte Kategorie -> automatisch zuordnen
    todo_id = await asyncio.to_thread(store.add_todo, request.app["db_path"], text, category)
    return web.json_response({"id": todo_id})


async def handle_todo_edit(request: web.Request) -> web.Response:
    todo_id = int(request.match_info["id"])
    data = await request.json()
    text = str(data.get("text")) if "text" in data else None
    category = str(data.get("category", "")).strip() or None
    ok = await asyncio.to_thread(
        store.update_todo, request.app["db_path"], todo_id, text, category)
    return web.json_response({"ok": ok})


async def handle_task_edit(request: web.Request) -> web.Response:
    task_id = int(request.match_info["id"])
    data = await request.json()
    title = str(data.get("title")) if "title" in data else None
    category = str(data.get("category", "")).strip() or None
    ok = await asyncio.to_thread(
        store.update_task, request.app["db_path"], task_id, title, category)
    return web.json_response({"ok": ok})


async def handle_todo_category(request: web.Request) -> web.Response:
    todo_id = int(request.match_info["id"])
    data = await request.json()
    ok = await asyncio.to_thread(
        store.set_todo_category, request.app["db_path"], todo_id,
        str(data.get("category", "")))
    return web.json_response({"ok": ok})


async def handle_task_category(request: web.Request) -> web.Response:
    task_id = int(request.match_info["id"])
    data = await request.json()
    ok = await asyncio.to_thread(
        store.set_task_category, request.app["db_path"], task_id,
        str(data.get("category", "")))
    return web.json_response({"ok": ok})


async def handle_todo_done(request: web.Request) -> web.Response:
    todo_id = int(request.match_info["id"])
    ok = await asyncio.to_thread(store.complete_todo, request.app["db_path"], todo_id)
    return web.json_response({"ok": ok})


async def handle_todo_reopen(request: web.Request) -> web.Response:
    todo_id = int(request.match_info["id"])
    ok = await asyncio.to_thread(store.reopen_todo, request.app["db_path"], todo_id)
    return web.json_response({"ok": ok})


async def handle_tasks_get(request: web.Request) -> web.Response:
    status = request.query.get("status", "open")
    tasks = await asyncio.to_thread(
        store.list_tasks, request.app["db_path"], status if status != "all" else None
    )
    return web.json_response({"tasks": tasks})


async def handle_task_status(request: web.Request) -> web.Response:
    task_id = int(request.match_info["id"])
    data = await request.json()
    ok = await asyncio.to_thread(
        store.set_task_status, request.app["db_path"], task_id, str(data.get("status", ""))
    )
    return web.json_response({"ok": ok})


async def handle_manager_tasks(request: web.Request) -> web.Response:
    """Manager jetzt laufen lassen: To-dos & Notizen -> neue Task-Vorschläge."""
    config = request.app["config"]
    if config is None:
        return web.json_response({"error": "Konfiguration unvollständig (.env)"}, status=400)
    from core import manager

    created = await asyncio.to_thread(manager.generate_tasks, config)
    return web.json_response({"created": created})


async def handle_interview(request: web.Request) -> web.Response:
    """Kennenlern-Interview: Antworten -> verdichtetes Profil (settings + Obsidian)."""
    config = request.app["config"]
    if config is None:
        return web.json_response({"error": "Konfiguration unvollständig (.env)"}, status=400)
    data = await request.json()
    answers = data.get("answers") or []
    if not isinstance(answers, list):
        return web.json_response({"error": "answers muss eine Liste sein"}, status=400)
    from core import manager

    profile = await asyncio.to_thread(manager.build_profile, config, answers)
    if not profile:
        return web.json_response({"error": "Keine verwertbaren Antworten"}, status=400)
    return web.json_response({"profile": profile})


async def handle_manager_events(request: web.Request) -> web.Response:
    """Event-Scout jetzt laufen lassen: Luma-/ICS-Quellen scannen."""
    config = request.app["config"]
    if config is None:
        return web.json_response({"error": "Konfiguration unvollständig (.env)"}, status=400)
    from core import manager

    created = await asyncio.to_thread(manager.scan_events, config)
    return web.json_response({"created": created})


# -------------------------------------------------------------- Statistiken

def _stats(db_path: Path) -> dict:
    """Kennzahlen für die Startseite (eine sqlite-Verbindung, nur Lesezugriffe)."""
    out = {"per_day": [], "per_source": [], "today": 0, "total": 0,
           "todos_open": 0, "tasks_open": 0}
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        day0 = time.time() - 6 * 86400
        out["per_day"] = [
            dict(r) for r in conn.execute(
                "SELECT date(ts, 'unixepoch', 'localtime') AS day, COUNT(*) AS n"
                " FROM messages WHERE ts >= ? GROUP BY day ORDER BY day", (day0,)
            )
        ]
        out["per_source"] = [
            dict(r) for r in conn.execute(
                "SELECT source, COUNT(*) AS n FROM messages GROUP BY source ORDER BY n DESC"
            )
        ]
        out["total"] = conn.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
        out["today"] = conn.execute(
            "SELECT COUNT(*) FROM messages"
            " WHERE date(ts, 'unixepoch', 'localtime') = date('now', 'localtime')"
        ).fetchone()[0]
        out["todos_open"] = conn.execute(
            "SELECT COUNT(*) FROM todos WHERE done = 0").fetchone()[0]
        out["tasks_open"] = conn.execute(
            "SELECT COUNT(*) FROM tasks WHERE status = 'open' AND kind != 'event'"
        ).fetchone()[0]
        conn.close()
    except sqlite3.Error:
        logger.exception("Statistik nicht lesbar")
    return out


async def handle_stats(request: web.Request) -> web.Response:
    # store._connect einmal anfassen, damit neue Tabellen (tasks) sicher existieren
    await asyncio.to_thread(store.list_tasks, request.app["db_path"], "open")
    return web.json_response(await asyncio.to_thread(_stats, request.app["db_path"]))


# ---------------------------------------------------------------- Warteliste
# Öffentlicher Endpoint für die Landingpage (von der Auth ausgenommen).
# Speichert lokal (SQLite) und synct nach Brevo, wenn BREVO_API_KEY +
# BREVO_LIST_ID in der .env stehen.

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")


def _brevo_sync(email: str) -> None:
    api_key = os.getenv("BREVO_API_KEY", "").strip()
    list_id = os.getenv("BREVO_LIST_ID", "").strip()
    if not api_key or not list_id.isdigit():
        return
    payload = json.dumps(
        {"email": email, "listIds": [int(list_id)], "updateEnabled": True}
    ).encode()
    req = urllib.request.Request(
        "https://api.brevo.com/v3/contacts", data=payload, method="POST",
        headers={"api-key": api_key, "Content-Type": "application/json"},
    )
    try:
        urllib.request.urlopen(req, timeout=15).read()
        logger.info("Warteliste: Kontakt zu Brevo gesynct")
    except Exception as e:  # Brevo-Ausfall darf die Anmeldung nicht blockieren
        logger.warning("Brevo-Sync fehlgeschlagen (E-Mail ist lokal gespeichert): %s", e)


async def handle_waitlist(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Ungültiges JSON"}, status=400)
    email = str(data.get("email", "")).strip().lower()[:200]
    tier = str(data.get("tier", "")).strip()[:40] or None
    if not _EMAIL_RE.match(email):
        return web.json_response({"error": "Bitte eine gültige E-Mail-Adresse angeben."}, status=400)
    await asyncio.to_thread(store.add_waitlist, request.app["db_path"], email, tier)
    await asyncio.to_thread(_brevo_sync, email)
    position = await asyncio.to_thread(store.waitlist_count, request.app["db_path"])
    # Bewusst immer ok (auch bei Duplikat) — keine E-Mail-Enumeration möglich
    return web.json_response({"ok": True, "position": position})


# --------------------------------------------- Ausgaben-Webhook (Apple Pay)
# Öffentlicher Endpoint für den iPhone-Kurzbefehl (Automation „Transaktion").
# Abgesichert über EXPENSE_HOOK_SECRET aus der .env — ohne Secret kein Zugriff.

def _parse_amount(raw) -> float | None:
    """'12,34 €', '12.34' oder Zahl -> float. None bei Müll."""
    if isinstance(raw, (int, float)):
        return float(raw) if raw > 0 else None
    s = re.sub(r"[^\d,.\-]", "", str(raw)).strip()
    if s.count(",") == 1 and (s.count(".") == 0 or s.rfind(",") > s.rfind(".")):
        s = s.replace(".", "").replace(",", ".")  # deutsches Format 1.234,56
    try:
        value = float(s)
    except ValueError:
        return None
    return value if value > 0 else None


async def handle_expense_hook(request: web.Request) -> web.Response:
    secret = os.getenv("EXPENSE_HOOK_SECRET", "").strip()
    if not secret:
        return web.json_response({"error": "Webhook nicht konfiguriert"}, status=503)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Ungültiges JSON"}, status=400)
    if not hmac.compare_digest(str(data.get("secret", "")), secret):
        return web.json_response({"error": "Falsches Secret"}, status=403)

    amount = _parse_amount(data.get("amount"))
    if amount is None:
        return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    merchant = str(data.get("merchant", "")).strip()[:200] or None
    note = str(data.get("note", "")).strip()[:500] or None
    expense_id = await asyncio.to_thread(
        store.add_expense, request.app["db_path"], amount, "EUR", merchant, "apple-pay", note
    )
    logger.info("Ausgabe erfasst: #%s %.2f EUR bei %s", expense_id, amount, merchant or "?")
    return web.json_response({"ok": True, "id": expense_id})


# ---------------------------------------------------------------- Finanzen
# Übersicht für den Finanzen-Tab: Ausgaben-Statistik, Konten/Wallets, Depot.
# Kurse kommen ohne API-Key von Yahoo Finance und werden 10 Minuten gecacht.

_QUOTE_TTL = 600
_quote_cache: dict[str, tuple[float | None, str, float]] = {}  # symbol -> (price, currency, ts)


def _fetch_quote(symbol: str) -> tuple[float | None, str]:
    cached = _quote_cache.get(symbol)
    if cached and time.time() - cached[2] < _QUOTE_TTL:
        return cached[0], cached[1]
    price, currency = None, ""
    try:
        req = urllib.request.Request(
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            + urllib.parse.quote(symbol) + "?range=1d&interval=1d",
            headers={"User-Agent": "Mozilla/5.0"},
        )
        data = json.loads(urllib.request.urlopen(req, timeout=10).read())
        meta = data["chart"]["result"][0]["meta"]
        price = float(meta["regularMarketPrice"])
        currency = str(meta.get("currency") or "")
    except Exception as e:
        logger.warning("Kurs für %s nicht abrufbar: %s", symbol, e)
    _quote_cache[symbol] = (price, currency, time.time())
    return price, currency


def _to_eur(value: float | None, currency: str) -> float | None:
    """Fremdwährung über Yahoo-Kurs (EUR<CUR>=X) in EUR umrechnen."""
    if value is None:
        return None
    cur = (currency or "EUR").upper()
    if cur == "EUR":
        return round(value, 2)
    rate, _ = _fetch_quote(f"EUR{cur}=X")  # z.B. EURUSD=X ~ 1.08 USD pro EUR
    if not rate:
        return None
    return round(value / rate, 2)


def _finance(db_path: Path) -> dict:
    out = {
        "month_spent": 0.0, "week_spent": 0.0,
        "by_category": [], "per_month": [], "per_month_cat": [], "recent": [],
        "accounts": [], "holdings": [], "invoices_open": [],
        "budgets": [], "subscriptions": [], "insights": {}, "goals": [],
        "networth": [], "month_income": 0.0,
        "categories": store.EXPENSE_CATEGORIES,
    }
    try:
        conn = sqlite3.connect(db_path)
        conn.row_factory = sqlite3.Row
        out["month_spent"] = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM expenses"
            " WHERE strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
            "     = strftime('%Y-%m', 'now', 'localtime')"
        ).fetchone()[0]
        out["week_spent"] = conn.execute(
            "SELECT COALESCE(SUM(amount), 0) FROM expenses WHERE created_ts >= ?",
            (time.time() - 7 * 86400,),
        ).fetchone()[0]
        out["by_category"] = [
            dict(r) for r in conn.execute(
                "SELECT COALESCE(category, 'Sonstiges') AS category,"
                "       SUM(amount) AS total, COUNT(*) AS n"
                " FROM expenses WHERE created_ts >= ?"
                " GROUP BY 1 ORDER BY total DESC",
                (time.time() - 30 * 86400,),
            )
        ]
        out["per_month"] = [
            dict(r) for r in conn.execute(
                "SELECT strftime('%Y-%m', created_ts, 'unixepoch', 'localtime') AS month,"
                "       SUM(amount) AS total"
                " FROM expenses WHERE created_ts >= ?"
                " GROUP BY month ORDER BY month",
                (time.time() - 183 * 86400,),
            )
        ]
        # 7 Monate zurück: der älteste angezeigte Monat braucht noch einen
        # Vormonat für den Vergleich im Insights-Popup
        out["per_month_cat"] = [
            dict(r) for r in conn.execute(
                "SELECT strftime('%Y-%m', created_ts, 'unixepoch', 'localtime') AS month,"
                "       COALESCE(category, 'Sonstiges') AS category, SUM(amount) AS total"
                " FROM expenses WHERE created_ts >= ?"
                " GROUP BY month, category ORDER BY month",
                (time.time() - 215 * 86400,),
            )
        ]
        out["recent"] = [
            dict(r) for r in conn.execute(
                "SELECT * FROM expenses ORDER BY created_ts DESC LIMIT 15")
        ]
        # Insights: laufender vs. letzter Monat je Kategorie + Top-Händler
        cmp_rows = conn.execute(
            "SELECT COALESCE(category, 'Sonstiges') AS category,"
            "  SUM(CASE WHEN strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
            "       = strftime('%Y-%m', 'now', 'localtime') THEN amount ELSE 0 END) AS cur,"
            "  SUM(CASE WHEN strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
            "       = strftime('%Y-%m', 'now', 'localtime', '-1 month') THEN amount ELSE 0 END) AS prev"
            " FROM expenses"
            " WHERE created_ts >= ? GROUP BY 1 HAVING cur > 0 OR prev > 0",
            (time.time() - 70 * 86400,),
        ).fetchall()
        out["insights"]["categories"] = sorted(
            [dict(r) for r in cmp_rows], key=lambda r: -(r["cur"] or 0))
        out["insights"]["top_merchants"] = [
            dict(r) for r in conn.execute(
                "SELECT merchant, SUM(amount) AS total, COUNT(*) AS n FROM expenses"
                " WHERE merchant IS NOT NULL"
                " AND strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
                "     = strftime('%Y-%m', 'now', 'localtime')"
                " GROUP BY lower(trim(merchant)) ORDER BY total DESC LIMIT 5")
        ]
        conn.close()
    except sqlite3.Error:
        logger.exception("Finanzdaten nicht lesbar")
    out["accounts"] = store.list_accounts(db_path)
    out["invoices_open"] = store.list_invoices(db_path, open_only=True)
    holdings = store.list_holdings(db_path)
    depot_eur = 0.0
    for h in holdings:
        price, currency = _fetch_quote(h["symbol"])
        h["price"] = price
        h["price_currency"] = currency
        h["value"] = round(price * h["quantity"], 2) if price is not None else None
        h["value_eur"] = _to_eur(h["value"], currency)
        h["buy_value_eur"] = _to_eur(
            h["buy_price"] * h["quantity"], currency) if h["buy_price"] else None
        if h["value_eur"]:
            depot_eur += h["value_eur"]
    out["holdings"] = holdings
    spent_by_cat = store.month_spent_by_category(db_path)
    out["budgets"] = [
        {**b, "spent": round(spent_by_cat.get(b["category"], 0.0), 2)}
        for b in store.list_budgets(db_path)
    ]
    out["subscriptions"] = store.detect_subscriptions(db_path)
    out["goals"] = store.list_goals(db_path)
    out["month_income"] = store.month_income(db_path)
    # Tages-Snapshot fürs Vermögensverlauf-Chart (lazy: beim Laden des Tabs)
    accounts_total = sum(a["balance"] for a in out["accounts"])
    store.snapshot_networth(db_path, round(accounts_total, 2), round(depot_eur, 2))
    out["networth"] = store.list_networth(db_path)
    return out


async def handle_finance(request: web.Request) -> web.Response:
    return web.json_response(await asyncio.to_thread(_finance, request.app["db_path"]))


async def handle_expense_post(request: web.Request) -> web.Response:
    """Ausgabe manuell im Dashboard erfassen."""
    data = await request.json()
    amount = _parse_amount(data.get("amount"))
    if amount is None:
        return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    merchant = str(data.get("merchant", "")).strip()[:200] or None
    note = str(data.get("note", "")).strip()[:500] or None
    category = str(data.get("category", "")).strip() or None
    if category and category not in store.EXPENSE_CATEGORIES:
        category = None
    expense_id = await asyncio.to_thread(
        store.add_expense, request.app["db_path"], amount, "EUR",
        merchant, "manuell", note, category)
    return web.json_response({"ok": True, "id": expense_id})


async def handle_expense_get(request: web.Request) -> web.Response:
    expense_id = int(request.match_info["id"])
    details = await asyncio.to_thread(
        store.expense_details, request.app["db_path"], expense_id)
    if details is None:
        return web.json_response({"error": "Nicht gefunden"}, status=404)
    return web.json_response(details)


async def handle_expense_update(request: web.Request) -> web.Response:
    expense_id = int(request.match_info["id"])
    data = await request.json()
    merchant = str(data.get("merchant"))[:200] if "merchant" in data else None
    note = str(data.get("note"))[:500] if "note" in data else None
    category = str(data.get("category", "")).strip() or None
    ok = await asyncio.to_thread(
        store.update_expense, request.app["db_path"], expense_id, merchant, note, category)
    return web.json_response({"ok": ok})


async def handle_expense_category(request: web.Request) -> web.Response:
    expense_id = int(request.match_info["id"])
    data = await request.json()
    ok = await asyncio.to_thread(
        store.set_expense_category, request.app["db_path"], expense_id,
        str(data.get("category", "")))
    return web.json_response({"ok": ok})


async def handle_account_post(request: web.Request) -> web.Response:
    data = await request.json()
    name = str(data.get("name", "")).strip()[:100]
    if not name:
        return web.json_response({"error": "Name fehlt"}, status=400)
    kind = str(data.get("kind", "konto")).strip()
    if kind not in ("konto", "wallet", "cash"):
        kind = "konto"
    balance = _parse_amount(data.get("balance")) if data.get("balance") not in (None, "") else 0.0
    account_id = await asyncio.to_thread(
        store.add_account, request.app["db_path"], name, kind, balance or 0.0)
    return web.json_response({"ok": True, "id": account_id})


async def handle_account_update(request: web.Request) -> web.Response:
    account_id = int(request.match_info["id"])
    data = await request.json()
    balance = None
    if data.get("balance") not in (None, ""):
        # Kontostand darf 0 oder negativ sein (Dispo) — _parse_amount ist hier zu streng
        try:
            balance = float(str(data["balance"]).replace(".", "").replace(",", ".")) \
                if isinstance(data["balance"], str) and "," in str(data["balance"]) \
                else float(data["balance"])
        except (TypeError, ValueError):
            return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    name = str(data.get("name", "")).strip()[:100] or None
    ok = await asyncio.to_thread(
        store.update_account, request.app["db_path"], account_id, balance, name)
    return web.json_response({"ok": ok})


async def handle_account_delete(request: web.Request) -> web.Response:
    account_id = int(request.match_info["id"])
    ok = await asyncio.to_thread(store.delete_account, request.app["db_path"], account_id)
    return web.json_response({"ok": ok})


async def handle_holding_post(request: web.Request) -> web.Response:
    data = await request.json()
    symbol = str(data.get("symbol", "")).strip().upper()[:20]
    if not re.fullmatch(r"[A-Z0-9.\-^=]{1,20}", symbol or ""):
        return web.json_response({"error": "Ungültiges Symbol"}, status=400)
    try:
        quantity = float(data.get("quantity"))
    except (TypeError, ValueError):
        return web.json_response({"error": "Ungültige Stückzahl"}, status=400)
    if quantity <= 0:
        return web.json_response({"error": "Ungültige Stückzahl"}, status=400)
    buy_price = _parse_amount(data.get("buy_price")) if data.get("buy_price") not in (None, "") else None
    holding_id = await asyncio.to_thread(
        store.add_holding, request.app["db_path"], symbol, quantity, buy_price)
    return web.json_response({"ok": True, "id": holding_id})


async def handle_holding_delete(request: web.Request) -> web.Response:
    holding_id = int(request.match_info["id"])
    ok = await asyncio.to_thread(store.delete_holding, request.app["db_path"], holding_id)
    return web.json_response({"ok": ok})


async def handle_budget_post(request: web.Request) -> web.Response:
    data = await request.json()
    category = str(data.get("category", "")).strip()
    try:
        amount = float(data.get("amount") or 0)
    except (TypeError, ValueError):
        return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    ok = await asyncio.to_thread(
        store.set_budget, request.app["db_path"], category, amount)
    return web.json_response({"ok": ok})


async def handle_goal_post(request: web.Request) -> web.Response:
    data = await request.json()
    title = str(data.get("title", "")).strip()[:100]
    target = _parse_amount(data.get("target"))
    if not title or target is None:
        return web.json_response({"error": "Titel oder Zielbetrag fehlt"}, status=400)
    saved = _parse_amount(data.get("saved")) if data.get("saved") not in (None, "") else 0.0
    goal_id = await asyncio.to_thread(
        store.add_goal, request.app["db_path"], title, target, saved or 0.0)
    return web.json_response({"ok": True, "id": goal_id})


async def handle_goal_update(request: web.Request) -> web.Response:
    goal_id = int(request.match_info["id"])
    data = await request.json()
    add = saved = None
    try:
        if data.get("add") not in (None, ""):
            add = float(str(data["add"]).replace(",", "."))
        elif data.get("saved") not in (None, ""):
            saved = float(str(data["saved"]).replace(",", "."))
    except (TypeError, ValueError):
        return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    ok = await asyncio.to_thread(
        store.update_goal, request.app["db_path"], goal_id, saved, add)
    return web.json_response({"ok": ok})


async def handle_goal_delete(request: web.Request) -> web.Response:
    goal_id = int(request.match_info["id"])
    ok = await asyncio.to_thread(store.delete_goal, request.app["db_path"], goal_id)
    return web.json_response({"ok": ok})


async def handle_income_post(request: web.Request) -> web.Response:
    data = await request.json()
    amount = _parse_amount(data.get("amount"))
    if amount is None:
        return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    note = str(data.get("note", "")).strip()[:200] or None
    income_id = await asyncio.to_thread(
        store.add_income, request.app["db_path"], amount, "manuell", note)
    return web.json_response({"ok": True, "id": income_id})


async def handle_income_hook(request: web.Request) -> web.Response:
    """Öffentlicher Webhook für Einnahmen (iPhone-Kurzbefehl), gleiches Secret
    wie der Ausgaben-Hook."""
    secret = os.getenv("EXPENSE_HOOK_SECRET", "").strip()
    if not secret:
        return web.json_response({"error": "Webhook nicht konfiguriert"}, status=503)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Ungültiges JSON"}, status=400)
    if not hmac.compare_digest(str(data.get("secret", "")), secret):
        return web.json_response({"error": "Falsches Secret"}, status=403)
    amount = _parse_amount(data.get("amount"))
    if amount is None:
        return web.json_response({"error": "Ungültiger Betrag"}, status=400)
    note = str(data.get("note", "")).strip()[:200] or None
    income_id = await asyncio.to_thread(
        store.add_income, request.app["db_path"], amount, "hook", note)
    logger.info("Einnahme erfasst: #%s %.2f EUR", income_id, amount)
    return web.json_response({"ok": True, "id": income_id})


async def handle_invoice_paid(request: web.Request) -> web.Response:
    invoice_id = int(request.match_info["id"])
    ok = await asyncio.to_thread(
        store.mark_invoice_paid, request.app["db_path"], invoice_id)
    return web.json_response({"ok": ok})


# ---------------------------------------------------------------- Kalender

_CAL_TTL = 300
_cal_cache: dict = {"ts": 0.0, "events": None, "error": None}


def _calendar_events(config: Config | None) -> dict:
    if time.time() - _cal_cache["ts"] < _CAL_TTL and _cal_cache["events"] is not None:
        return {"events": _cal_cache["events"], "error": _cal_cache["error"]}
    events, error = [], None
    if config is None or not os.getenv("CALDAV_APP_PASSWORD", "").strip():
        error = "Kalender nicht verbunden — CALDAV_* in der .env eintragen."
    else:
        try:
            from integrations import calendar_caldav
            events = calendar_caldav.list_events(config, days=60)
        except Exception as e:
            logger.exception("Kalender nicht lesbar")
            error = f"Kalender nicht erreichbar: {e}"
    _cal_cache.update(ts=time.time(), events=events, error=error)
    return {"events": events, "error": error}


async def handle_calendar(request: web.Request) -> web.Response:
    return web.json_response(
        await asyncio.to_thread(_calendar_events, request.app["config"]))


async def handle_calendar_create(request: web.Request) -> web.Response:
    config = request.app["config"]
    if config is None or not os.getenv("CALDAV_APP_PASSWORD", "").strip():
        return web.json_response({"error": "Kalender nicht verbunden"}, status=400)
    data = await request.json()
    title = str(data.get("title", "")).strip()[:200]
    date = str(data.get("date", "")).strip()
    start_time = str(data.get("time", "")).strip() or "09:00"
    end_time = str(data.get("end_time", "")).strip()
    location = str(data.get("location", "")).strip()[:200] or None
    if not title or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) \
            or not re.fullmatch(r"\d{2}:\d{2}", start_time):
        return web.json_response({"error": "Titel oder Datum fehlt"}, status=400)
    # Bis-Zeit nur übernehmen, wenn gültig und nach der Von-Zeit — sonst +1h-Default
    end_iso = None
    if re.fullmatch(r"\d{2}:\d{2}", end_time) and end_time > start_time:
        end_iso = f"{date}T{end_time}"
    from integrations import calendar_caldav
    try:
        msg = await asyncio.to_thread(
            calendar_caldav.create_event, config, title, f"{date}T{start_time}",
            end_iso, location)
    except Exception as e:
        logger.exception("Termin konnte nicht angelegt werden")
        return web.json_response({"error": f"Kalender-Fehler: {e}"}, status=502)
    _cal_cache["ts"] = 0.0  # Cache invalidieren, damit der Termin sofort auftaucht
    return web.json_response({"ok": True, "message": msg})


# ------------------------------------------------------------------- Login
#
# Optional: DASHBOARD_PASSWORD in der .env setzen -> Dashboard verlangt Login.
# Pflicht, sobald das Dashboard nicht nur auf 127.0.0.1 lauscht (DASHBOARD_BIND).

def _dashboard_password() -> str:
    return os.getenv("DASHBOARD_PASSWORD", "").strip()


_SESSION_MAX_AGE = 30 * 24 * 3600
_LOGIN_MAX_FAILS = 5           # Fehlversuche pro IP …
_LOGIN_WINDOW = 15 * 60        # … innerhalb von 15 Minuten -> gesperrt


def _client_ip(request: web.Request) -> str:
    """Echte Client-IP, auch hinter dem Reverse Proxy (Caddy setzt X-Forwarded-For)."""
    fwd = request.headers.get("X-Forwarded-For", "")
    if fwd:
        return fwd.split(",")[0].strip()
    return request.remote or "?"


@web.middleware
async def security_headers_middleware(request: web.Request, handler):
    resp = await handler(request)
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return resp


@web.middleware
async def auth_middleware(request: web.Request, handler):
    if not _dashboard_password():
        return await handler(request)
    # Nur Login und die Webhooks (eigenes Secret) sind ohne Session erreichbar.
    # Das Dashboard selbst ist NICHT öffentlich.
    if request.path in ("/login", "/api/login", "/api/waitlist",
                        "/api/hooks/expense", "/api/hooks/income"):
        return await handler(request)
    if request.cookies.get("dash_session", "") in request.app["sessions"]:
        return await handler(request)
    if request.path.startswith("/api/"):
        return web.json_response({"error": "Nicht angemeldet"}, status=401)
    raise web.HTTPFound("/login")


async def handle_login_page(request: web.Request) -> web.FileResponse:
    return web.FileResponse(STATIC_DIR / "login.html")


async def handle_login(request: web.Request) -> web.Response:
    try:
        data = await request.json()
    except Exception:
        return web.json_response({"error": "Ungültiges JSON"}, status=400)

    # Rate-Limit: nach zu vielen Fehlversuchen pro IP vorübergehend sperren
    now = time.time()
    fails: dict = request.app["login_fails"]
    for ip in [ip for ip, (_, ts) in fails.items() if now - ts > _LOGIN_WINDOW]:
        del fails[ip]
    ip = _client_ip(request)
    count, _ = fails.get(ip, (0, now))
    if count >= _LOGIN_MAX_FAILS:
        return web.json_response(
            {"error": "Zu viele Fehlversuche – bitte in 15 Minuten erneut."}, status=429)

    password = _dashboard_password()
    if not password or not hmac.compare_digest(str(data.get("password", "")), password):
        fails[ip] = (count + 1, now)
        await asyncio.sleep(1.5)  # Brute-Force bremsen
        return web.json_response({"error": "Falsches Passwort"}, status=403)

    fails.pop(ip, None)
    token = secrets.token_urlsafe(32)
    sessions: dict = request.app["sessions"]
    sessions[token] = now
    # Abgelaufene Sessions serverseitig wegwerfen (Cookie-max_age allein reicht nicht)
    for old in [t for t, ts in sessions.items() if now - ts > _SESSION_MAX_AGE]:
        del sessions[old]
    resp = web.json_response({"ok": True})
    # Hinter dem Reverse Proxy (Caddy, HTTPS) Cookie nur über TLS ausliefern
    secure = request.headers.get("X-Forwarded-Proto", request.scheme) == "https"
    resp.set_cookie("dash_session", token, httponly=True, samesite="Lax",
                    max_age=_SESSION_MAX_AGE, secure=secure)
    return resp


# -------------------------------------------------------------------- Setup

def build_web_app(config: Config | None, mode: str) -> web.Application:
    app = web.Application(middlewares=[security_headers_middleware, auth_middleware])
    app["config"] = config
    app["db_path"] = _db_path(config)
    app["mode"] = mode
    app["sessions"] = {}      # token -> Login-Zeitstempel
    app["login_fails"] = {}   # ip -> (Fehlversuche, Zeitstempel)
    app.router.add_get("/", handle_index)
    app.router.add_get("/app", handle_index)
    app.router.add_get("/login", handle_login_page)
    app.router.add_post("/api/login", handle_login)
    app.router.add_get("/api/status", handle_status)
    app.router.add_get("/api/settings", handle_settings_get)
    app.router.add_post("/api/settings", handle_settings_post)
    app.router.add_post("/api/briefing/preview", handle_briefing_preview)
    app.router.add_post("/api/check/{tool:[a-z\\-]+}", handle_check)
    app.router.add_post("/api/check-all", handle_check_all)
    app.router.add_get("/api/hook-info", handle_hook_info)
    app.router.add_post("/api/luma/sync", handle_luma_sync)
    app.router.add_get("/api/luma/status", handle_luma_status)
    app.router.add_get("/api/parcels", handle_parcels_get)
    app.router.add_post("/api/parcels/{id:\\d+}/delete", handle_parcel_delete)
    app.router.add_get("/api/todos", handle_todos_get)
    app.router.add_post("/api/todos", handle_todos_post)
    app.router.add_post("/api/todos/{id:\\d+}/done", handle_todo_done)
    app.router.add_post("/api/todos/{id:\\d+}/reopen", handle_todo_reopen)
    app.router.add_post("/api/todos/{id:\\d+}/category", handle_todo_category)
    app.router.add_post("/api/todos/{id:\\d+}/edit", handle_todo_edit)
    app.router.add_post("/api/tasks/{id:\\d+}/edit", handle_task_edit)
    app.router.add_post("/api/hooks/expense", handle_expense_hook)
    app.router.add_get("/api/tasks", handle_tasks_get)
    app.router.add_post("/api/tasks/{id:\\d+}/category", handle_task_category)
    app.router.add_post("/api/tasks/{id:\\d+}", handle_task_status)
    app.router.add_get("/api/finance", handle_finance)
    app.router.add_post("/api/expenses", handle_expense_post)
    app.router.add_get("/api/expenses/{id:\\d+}", handle_expense_get)
    app.router.add_post("/api/expenses/{id:\\d+}", handle_expense_update)
    app.router.add_post("/api/expenses/{id:\\d+}/category", handle_expense_category)
    app.router.add_post("/api/accounts", handle_account_post)
    app.router.add_post("/api/accounts/{id:\\d+}", handle_account_update)
    app.router.add_post("/api/accounts/{id:\\d+}/delete", handle_account_delete)
    app.router.add_post("/api/holdings", handle_holding_post)
    app.router.add_post("/api/holdings/{id:\\d+}/delete", handle_holding_delete)
    app.router.add_post("/api/budgets", handle_budget_post)
    app.router.add_post("/api/goals", handle_goal_post)
    app.router.add_post("/api/goals/{id:\\d+}", handle_goal_update)
    app.router.add_post("/api/goals/{id:\\d+}/delete", handle_goal_delete)
    app.router.add_post("/api/incomes", handle_income_post)
    app.router.add_post("/api/hooks/income", handle_income_hook)
    app.router.add_post("/api/invoices/{id:\\d+}/paid", handle_invoice_paid)
    app.router.add_get("/api/calendar", handle_calendar)
    app.router.add_post("/api/calendar", handle_calendar_create)
    app.router.add_post("/api/manager/tasks", handle_manager_tasks)
    app.router.add_post("/api/manager/events", handle_manager_events)
    app.router.add_post("/api/interview", handle_interview)
    app.router.add_post("/api/waitlist", handle_waitlist)
    app.router.add_get("/api/stats", handle_stats)
    return app


async def start_dashboard(config: Config | None, mode: str = "bot") -> web.AppRunner:
    """Startet das Dashboard und gibt den Runner zurück.

    Default nur lokal (127.0.0.1). Andere Bind-Adresse via DASHBOARD_BIND —
    aber nie ohne DASHBOARD_PASSWORD, sonst stünde das Dashboard offen im Netz.
    """
    port = int(os.getenv("DASHBOARD_PORT", DEFAULT_PORT))
    bind = os.getenv("DASHBOARD_BIND", "127.0.0.1").strip() or "127.0.0.1"
    if bind not in ("127.0.0.1", "localhost") and not _dashboard_password():
        logger.warning(
            "DASHBOARD_BIND=%s ohne DASHBOARD_PASSWORD — bleibe sicherheitshalber auf 127.0.0.1",
            bind,
        )
        bind = "127.0.0.1"
    runner = web.AppRunner(build_web_app(config, mode))
    await runner.setup()
    site = web.TCPSite(runner, bind, port)
    await site.start()
    logger.info("Dashboard läuft: http://%s:%s", bind, port)
    return runner


# ---------------------------------------------------- Standalone-Betrieb

async def _run_standalone() -> None:
    load_dotenv()
    try:
        config: Config | None = load_config()
    except ConfigError:
        config = None  # Telegram-Daten fehlen noch – Dashboard läuft trotzdem

    await start_dashboard(config, mode="standalone")
    port = int(os.getenv("DASHBOARD_PORT", DEFAULT_PORT))
    print(f"🖥️  Dashboard läuft: http://127.0.0.1:{port}  (Stoppen mit Ctrl+C)")
    await asyncio.Event().wait()


def main() -> None:
    logging.basicConfig(level=logging.INFO)
    try:
        asyncio.run(_run_standalone())
    except KeyboardInterrupt:
        print("\nDashboard gestoppt.")


if __name__ == "__main__":
    main()

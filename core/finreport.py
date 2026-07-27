"""Freitags-Finanzreport: kompakte Wochenzusammenfassung als WhatsApp-Nachricht.

Nutzt nur lokale Daten (SQLite) plus die gecachten Kurse des Dashboards —
kein LLM nötig, damit der Report auch ohne API-Guthaben zuverlässig kommt.
"""

from __future__ import annotations

import logging
import sqlite3
import time

from core.config import Config
from db import store

logger = logging.getLogger(__name__)


def _eur(n: float) -> str:
    return f"{n:,.2f} €".replace(",", "X").replace(".", ",").replace("X", ".")


def build_report(config: Config) -> str:
    db = config.db_path
    try:
        week = store.list_expenses(db, days=7)
        week_sum = sum(e["amount"] for e in week)
        by_cat: dict[str, float] = {}
        for e in week:
            c = e["category"] or "Sonstiges"
            by_cat[c] = by_cat.get(c, 0.0) + e["amount"]
        top_cat = max(by_cat.items(), key=lambda kv: kv[1]) if by_cat else None

        with sqlite3.connect(db) as conn:
            month_sum = conn.execute(
                "SELECT COALESCE(SUM(amount), 0) FROM expenses"
                " WHERE strftime('%Y-%m', created_ts, 'unixepoch', 'localtime')"
                "     = strftime('%Y-%m', 'now', 'localtime')"
            ).fetchone()[0]

        lines = ["Dein Finanz-Freitag", ""]
        lines.append(f"Diese Woche: {_eur(week_sum)} ({len(week)} Zahlungen)")
        if top_cat:
            lines.append(f"Top-Kategorie: {top_cat[0]} mit {_eur(top_cat[1])}")
        lines.append(f"Diesen Monat gesamt: {_eur(month_sum)}")

        budgets = store.list_budgets(db)
        if budgets:
            spent = store.month_spent_by_category(db)
            hot = [
                f"• {b['category']}: {_eur(spent.get(b['category'], 0.0))}"
                f" / {_eur(b['amount'])}"
                for b in budgets
            ]
            lines += ["", "Budgets:"] + hot

        subs = store.detect_subscriptions(db)
        if subs:
            total = sum(s["monthly"] for s in subs)
            lines += ["", f"Abos & Wiederkehrendes: {_eur(total)}/Monat"
                          f" ({len(subs)} erkannt)"]

        networth = store.list_networth(db, days=8)
        if networth:
            last = networth[-1]
            total_now = last["accounts_total"] + last["depot_total"]
            lines += ["", f"Vermögen: {_eur(total_now)}"
                          f" (Konten {_eur(last['accounts_total'])},"
                          f" Depot {_eur(last['depot_total'])})"]
            if len(networth) > 1:
                first = networth[0]
                delta = total_now - (first["accounts_total"] + first["depot_total"])
                lines.append(f"{'+' if delta >= 0 else ''}{_eur(delta)} zur Vorwoche")

        invoices = store.list_invoices(db, open_only=True)
        if invoices:
            lines += ["", f"{len(invoices)} offene Rechnung"
                          f"{'en' if len(invoices) != 1 else ''} — Details im Dashboard."]

        return "\n".join(lines)
    except Exception:
        logger.exception("Finanzreport fehlgeschlagen")
        return ""

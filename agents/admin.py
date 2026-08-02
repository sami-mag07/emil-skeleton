"""Admin-Agent: Rechnungen erfassen (Foto/PDF per Vision) und Fälligkeiten verwalten."""

from __future__ import annotations

import base64
import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from core import settings as runtime_settings
from core.config import Config
from core.llm import get_client, run_tool_loop, tool
from db import store

logger = logging.getLogger(__name__)

_SYSTEM = """Du bist der Admin-Assistent deines Nutzers – zuständig für Rechnungen, Fälligkeiten und Ausgaben.
Aktuelle Zeit: {now} ({tz}).

Regeln:
- Antworte kurz und auf Deutsch.
- Beim Auflisten: mit IDs, Betrag, Fälligkeitsdatum; überfällige zuerst und markieren.
- Rechnungen manuell anlegen geht auch per Text („Miete 850€ fällig am 1.8.").
- Ausgaben (list_expenses): Apple-Pay-Käufe landen automatisch hier. Bei Fragen wie
  „was hab ich ausgegeben?" nenne zuerst die SUMME, dann die größten Posten.
  Manuell erwähnte Käufe („hab grad 20€ für Pizza ausgegeben") mit add_expense erfassen.
"""

_TOOLS = [
    tool("add_invoice", "Rechnung manuell erfassen.",
         {"vendor": {"type": "string", "description": "Absender/Firma"},
          "amount": {"type": "number"},
          "currency": {"type": "string", "description": "Standard EUR"},
          "due_date": {"type": "string", "description": "Fällig am, 'YYYY-MM-DD'"},
          "note": {"type": "string"}},
         required=["vendor"]),
    tool("list_invoices", "Rechnungen auflisten.",
         {"open_only": {"type": "boolean", "description": "nur offene (Standard true)"}}),
    tool("mark_invoice_paid", "Rechnung als bezahlt markieren.",
         {"invoice_id": {"type": "integer"}}, required=["invoice_id"]),
    tool("list_expenses", "Ausgaben der letzten Tage auflisten (inkl. Apple Pay).",
         {"days": {"type": "integer", "description": "Zeitraum in Tagen (Standard 30)"}}),
    tool("add_expense", "Eine Ausgabe manuell erfassen.",
         {"amount": {"type": "number", "description": "Betrag in Euro"},
          "merchant": {"type": "string", "description": "Händler/Zweck"},
          "note": {"type": "string"}},
         required=["amount"]),
]

_EXTRACT_PROMPT = (
    "Extrahiere aus diesem Dokument die Rechnungsdaten und antworte NUR mit JSON:\n"
    '{"vendor": "Absender/Firma", "amount": 0.0, "currency": "EUR", '
    '"due_date": "YYYY-MM-DD oder null", "note": "kurze Beschreibung"}\n'
    "Wenn es keine Rechnung ist, setze vendor auf null und beschreibe in note, was es ist."
)


def _handlers(config: Config) -> dict:
    db = config.db_path
    return {
        "add_invoice": lambda vendor, amount=None, currency="EUR", due_date=None, note=None:
            f"Rechnung #{store.add_invoice(db, vendor, amount, currency, due_date, note)} erfasst.",
        "list_invoices": lambda open_only=True: json.dumps(
            [{"id": i["id"], "von": i["vendor"], "betrag": i["amount"],
              "währung": i["currency"], "fällig": i["due_date"], "bezahlt": bool(i["paid"])}
             for i in store.list_invoices(db, open_only)], ensure_ascii=False),
        "mark_invoice_paid": lambda invoice_id: (
            f"Rechnung #{invoice_id} als bezahlt markiert." if store.mark_invoice_paid(db, invoice_id)
            else f"Rechnung #{invoice_id} nicht gefunden oder schon bezahlt."),
        "list_expenses": lambda days=30: json.dumps(
            {"summe": round(sum(e["amount"] for e in store.list_expenses(db, days)), 2),
             "ausgaben": [
                 {"datum": datetime.fromtimestamp(e["created_ts"]).strftime("%d.%m. %H:%M"),
                  "betrag": e["amount"], "händler": e["merchant"], "quelle": e["source"]}
                 for e in store.list_expenses(db, days)]}, ensure_ascii=False),
        "add_expense": lambda amount, merchant=None, note=None:
            f"Ausgabe #{store.add_expense(db, amount, 'EUR', merchant, 'manuell', note)}"
            f" erfasst: {amount:.2f} € bei {merchant or 'unbekannt'}.",
    }


def run(config: Config, task: str) -> str:
    now = datetime.now(ZoneInfo(config.timezone))
    system = _SYSTEM.format(now=now.strftime("%A, %d.%m.%Y %H:%M"), tz=config.timezone)
    return run_tool_loop(
        config, runtime_settings.agent_model(config), system,
        [{"role": "user", "content": task}], _TOOLS, _handlers(config),
    )


def process_document(config: Config, data: bytes, filename: str, mime: str) -> str:
    """Foto/PDF einer Rechnung: Daten per Vision extrahieren und speichern."""
    if config.mock_llm:
        return f"[Mock] Dokument {filename} empfangen."

    client = get_client(config)
    b64 = base64.b64encode(data).decode()
    if mime == "application/pdf":
        content_part = {"type": "input_file", "filename": filename,
                        "file_data": f"data:application/pdf;base64,{b64}"}
    else:
        content_part = {"type": "input_image", "image_url": f"data:{mime};base64,{b64}"}

    response = client.responses.create(
        model=runtime_settings.agent_model(config),
        input=[{"role": "user",
                "content": [{"type": "input_text", "text": _EXTRACT_PROMPT}, content_part]}],
    )
    raw = response.output_text.strip()
    if raw.startswith("```"):
        raw = raw.strip("`")
        raw = raw[raw.find("{"): raw.rfind("}") + 1]
    try:
        info = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Konnte Vision-Antwort nicht parsen: %s", raw[:200])
        return f"Ich konnte das Dokument nicht sicher auslesen. Rohergebnis:\n{raw[:500]}"

    if not info.get("vendor"):
        return f"📎 Das sieht nicht nach einer Rechnung aus: {info.get('note') or 'unbekanntes Dokument'}"

    inv_id = store.add_invoice(
        config.db_path, info["vendor"], info.get("amount"),
        info.get("currency") or "EUR", info.get("due_date"), info.get("note"),
    )
    amount = info.get("amount")
    amount_txt = f"{amount:.2f} {info.get('currency') or 'EUR'}" if amount is not None else "Betrag unklar"
    due = info.get("due_date") or "kein Fälligkeitsdatum erkannt"
    return (f"🧾 Rechnung #{inv_id} erfasst:\n"
            f"• Von: {info['vendor']}\n• Betrag: {amount_txt}\n• Fällig: {due}")

"""Capture-Agent: To-dos, Ideen/Notizen und Erinnerungen."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from core import settings as runtime_settings
from core.config import Config
from core.llm import run_tool_loop, tool
from db import store

_SYSTEM = """Du bist der Capture-Assistent deines Nutzers – zuständig für To-dos, Ideen/Notizen und Erinnerungen.
Aktuelle Zeit: {now} ({tz}).

Regeln:
- Antworte kurz und auf Deutsch, bestätige knapp was du gespeichert hast.
- Erinnerungen: Rechne relative Zeiten („in 2 Stunden", „morgen 9 Uhr") selbst in
  ein ISO-Datum 'YYYY-MM-DDTHH:MM' um. Liegt die Zeit in der Vergangenheit, frage nach.
- Wenn unklar ist, ob etwas ein To-do, eine Idee oder eine Erinnerung ist:
  To-do = etwas zu erledigen, Erinnerung = braucht eine Uhrzeit, sonst Notiz/Idee.
- Beim Auflisten: nummeriert und kompakt, mit IDs (damit der Nutzer „hak Nr. 3 ab" sagen kann).
"""

_TOOLS = [
    tool("add_todo", "Neues To-do speichern.", {"text": {"type": "string"}}, required=["text"]),
    tool("list_todos", "To-dos auflisten.",
         {"include_done": {"type": "boolean", "description": "auch erledigte (Standard false)"}}),
    tool("complete_todo", "To-do als erledigt abhaken.",
         {"todo_id": {"type": "integer"}}, required=["todo_id"]),
    tool("add_note", "Notiz oder Idee speichern.",
         {"text": {"type": "string"},
          "kind": {"type": "string", "enum": ["notiz", "idee"]}}, required=["text"]),
    tool("list_notes", "Letzte Notizen/Ideen auflisten.",
         {"limit": {"type": "integer", "description": "Standard 20"}}),
    tool("set_reminder", "Erinnerung setzen – wird zur Uhrzeit per WhatsApp/Telegram geschickt "
         "und zusätzlich in der Erinnerungen-App angelegt.",
         {"text": {"type": "string"},
          "due_iso": {"type": "string", "description": "'YYYY-MM-DDTHH:MM' (lokale Zeit)"}},
         required=["text", "due_iso"]),
    tool("list_reminders", "Ausstehende Erinnerungen auflisten.", {}),
]


def _fmt_ts(ts: float, tz: ZoneInfo) -> str:
    return datetime.fromtimestamp(ts, tz).strftime("%d.%m. %H:%M")


def _handlers(config: Config) -> dict:
    db = config.db_path
    tz = ZoneInfo(config.timezone)

    def set_reminder(text: str, due_iso: str) -> str:
        due = datetime.fromisoformat(due_iso)
        if due.tzinfo is None:
            due = due.replace(tzinfo=tz)
        rid = store.add_reminder(db, text, due.timestamp())
        _queue_apple_reminder(rid, text, due)
        return f"Erinnerung #{rid} gesetzt für {due.strftime('%d.%m.%Y %H:%M')} (auch in Apple-Erinnerungen)"

    def _queue_apple_reminder(rid: int, text: str, due: datetime) -> None:
        """Erinnerung für die Apple-Erinnerungen-App vormerken.

        Die Mac-Bridge (scripts/emil_mac_bridge.sh) holt die Datei ab und legt
        sie per AppleScript in der Erinnerungen-App an. Fehler hier dürfen die
        eigentliche Erinnerung (WhatsApp/Telegram) nie blockieren.
        """
        try:
            outbox = db.parent / "apple-outbox"
            outbox.mkdir(parents=True, exist_ok=True)
            payload = {"text": text, "due": due.strftime("%Y-%m-%dT%H:%M")}
            (outbox / f"reminder-{rid}.json").write_text(
                json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            import logging
            logging.getLogger(__name__).exception("Apple-Outbox-Eintrag fehlgeschlagen")

    def list_reminders() -> str:
        items = store.list_reminders(db)
        return json.dumps(
            [{"id": r["id"], "wann": _fmt_ts(r["due_ts"], tz), "text": r["text"]} for r in items],
            ensure_ascii=False,
        )

    return {
        "add_todo": lambda text: f"To-do #{store.add_todo(db, text)} gespeichert.",
        "list_todos": lambda include_done=False: json.dumps(
            [{"id": t["id"], "text": t["text"], "erledigt": bool(t["done"])}
             for t in store.list_todos(db, include_done)], ensure_ascii=False),
        "complete_todo": lambda todo_id: (
            f"To-do #{todo_id} abgehakt." if store.complete_todo(db, todo_id)
            else f"To-do #{todo_id} nicht gefunden oder schon erledigt."),
        "add_note": lambda text, kind="notiz": f"{kind.capitalize()} #{store.add_note(db, text, kind)} gespeichert.",
        "list_notes": lambda limit=20: json.dumps(
            [{"id": n["id"], "art": n["kind"], "text": n["text"]}
             for n in store.list_notes(db, limit)], ensure_ascii=False),
        "set_reminder": set_reminder,
        "list_reminders": list_reminders,
    }


def run(config: Config, task: str) -> str:
    now = datetime.now(ZoneInfo(config.timezone))
    system = _SYSTEM.format(now=now.strftime("%A, %d.%m.%Y %H:%M"), tz=config.timezone)
    return run_tool_loop(
        config, runtime_settings.agent_model(config), system,
        [{"role": "user", "content": task}], _TOOLS, _handlers(config),
    )

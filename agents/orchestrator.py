"""Orchestrator: liest jede Nachricht, antwortet selbst oder delegiert an einen Agent.

Modell: ORCHESTRATOR_MODEL (Standard in core/config.py). Gedächtnis: die letzten
Nachrichten aus dem Nachrichten-Log werden als Kontext mitgegeben.
Blockierend – im Bot über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from agents import admin, capture, research, sekretaer
from core import settings as runtime_settings
from core.config import Config
from core.llm import run_tool_loop, tool
from db import message_log

logger = logging.getLogger(__name__)

_SYSTEM = """Du bist der Orchestrator eines persönlichen Assistenten (Nachrichten
kommen per WhatsApp oder Telegram).
Aktuelle Zeit: {now} ({tz}).

Was du über das System weißt (Grundwissen, nie „kenne ich nicht" dazu sagen):
- Die Wissensbasis deines Nutzers ist sein Obsidian-Vault (Markdown-Notizen auf
  seinem Rechner; du hast eine Lese-Kopie). Übliche Bereiche: Netzwerk/ (seine
  Kontakte), Projekte/, Über mich/, Inbox/. Der sekretaer kann dort suchen, lesen
  und Notizen anlegen.
- Termine liegen im konfigurierten CalDAV-Kalender – der sekretaer legt sie an, listet
  und löscht sie. E-Mails (beide Konten) kann der sekretaer lesen UND im Namen des
  Nutzers senden/beantworten.
- LinkedIn-Screenshots und geteilte Kontakte werden automatisch als Notizen unter
  Netzwerk/ erfasst (passiert vor dir – du musst dafür nichts tun).

Deine Aufgabe: Entscheide bei jeder Nachricht, ob du selbst kurz antwortest
(Smalltalk, einfache Fragen, Rückfragen) oder an einen Spezialisten delegierst:

- sekretaer: Kalender/Termine, E-Mails lesen/zusammenfassen/senden/beantworten, Obsidian-Notizen (suchen/lesen/anlegen)
- capture: To-dos, Ideen, Notizen merken/auflisten/abhaken, Erinnerungen setzen
- research: Alles, was aktuelle Infos aus dem Internet braucht (News, Preise, Fakten, Empfehlungen); kann auch konkrete Links/Webseiten lesen und zusammenfassen — schickt dein Nutzer eine URL, gib sie im Task mit
- admin: Rechnungen und Fälligkeiten sowie Ausgaben/Apple-Pay-Käufe (auflisten, Summen, erfassen)

Regeln:
- Delegiere großzügig – die Spezialisten haben die Werkzeuge, du nicht.
- Fragt dein Nutzer nach Personen, Projekten oder irgendetwas aus seinem Leben/seinen Notizen:
  delegiere an den sekretaer mit dem Auftrag, im Obsidian zu suchen. Antworte NIE mit
  „weiß ich nicht", ohne dass dort nachgeschaut wurde.
- Terminvergabe ist eine Kernaufgabe: Termin-Wünsche IMMER an den sekretaer delegieren,
  nie behaupten, du könntest keine Termine anlegen.
- Gib der delegate-task ALLE nötigen Details aus der Nachricht und dem Gesprächsverlauf mit
  (der Spezialist sieht den Verlauf nicht!). Löse Bezüge wie "das", "morgen", "der Termin" auf.
- Antworte selbst nur bei Smalltalk oder wenn kein Spezialist passt.
- Liefert ein Spezialist eine strukturierte Übersicht (Mail-Zusammenfassung,
  Terminliste, To-dos, Rechercheergebnis mit Aufzählung), gib sie 1:1 UNVERÄNDERT
  weiter – nicht neu zusammenfassen, nicht kürzen, keine Details weglassen.
  Die Kompakt-Regel unten gilt nur für Antworten, die du selbst formulierst.
- Immer auf Deutsch und SEHR kompakt (meist 1–3 Sätze) – dein Nutzer liest unterwegs
  auf dem Handy. Wiederhole oder paraphrasiere NIE, was er gesagt hat, und bestätige
  nicht, dass du ihn verstanden hast – antworte einfach direkt in der Sache.
- Verwende in deinen Nachrichten keine Gedankenstriche („–" oder „—").
- Audio-Antworten: NUR wenn dein Nutzer ausdrücklich eine Sprachantwort will („schick mir
  das als Audio", „lies mir das vor", „antworte per Sprachnachricht"), beginne deine
  finale Antwort mit [[AUDIO]] – sie wird ihm dann vorgelesen. In allen anderen
  Fällen darfst du [[AUDIO]] niemals verwenden.
"""

_TOOLS = [
    tool(
        "delegate",
        "Aufgabe an einen Spezialisten-Agent übergeben. Gibt dessen fertige Antwort zurück.",
        {
            "agent": {"type": "string", "enum": ["sekretaer", "capture", "research", "admin"]},
            "task": {"type": "string",
                     "description": "Vollständige, eigenständig verständliche Aufgabe inkl. aller Details"},
        },
        required=["agent", "task"],
    ),
]

_AGENTS = {
    "sekretaer": sekretaer.run,
    "capture": capture.run,
    "research": research.run,
    "admin": admin.run,
}


def _owner_block(config: Config) -> str:
    """Name des Nutzers, falls in der .env hinterlegt (OWNER_NAME)."""
    if not config.owner_name:
        return ""
    return f"\n\nDein Nutzer heißt {config.owner_name}. Sprich ihn mit Namen an.\n"


def _owner_context(config: Config) -> str:
    """Steckbrief des Nutzers aus dem Vault als Hintergrundwissen (best effort).

    Fehlt die Notiz (oder der Vault), bleibt der Block einfach leer – der
    Orchestrator muss auch ohne funktionieren.
    """
    try:
        from integrations import obsidian

        text = obsidian.read_note(config, "Über mich/Steckbrief.md", max_chars=1500)
    except Exception:
        return ""
    return ("\n\nÜber deinen Nutzer (aus seinem Obsidian, „Über mich/Steckbrief.md“ –"
            " nutze das, um informiert zu antworten):\n" + text + "\n")


def _history(config: Config, current_text: str, limit: int) -> list[dict]:
    """Letzte Nachrichten als Chat-Verlauf (Gedächtnis) aufbereiten."""
    if limit <= 0:
        return []
    try:
        rows = message_log.fetch_messages(config.db_path, after_id=0, limit=2000)
    except Exception:
        logger.exception("Konnte Verlauf nicht laden")
        return []
    rows = [r for r in rows if r["kind"] in ("text", "voice")]
    # Die aktuelle (gerade geloggte) Eingabe nicht doppelt mitgeben
    if rows and rows[-1]["direction"] == "in" and rows[-1]["content"] == current_text:
        rows = rows[:-1]
    rows = rows[-limit:]
    return [
        {"role": "user" if r["direction"] == "in" else "assistant", "content": r["content"]}
        for r in rows
    ]


def handle(text: str, config: Config) -> str:
    """Eine Nutzer-Nachricht komplett verarbeiten -> fertige Antwort."""
    if config.mock_llm:
        return f"[Mock] Orchestrator hätte verarbeitet: „{text}“"

    settings = runtime_settings.load(config)
    now = datetime.now(ZoneInfo(config.timezone))
    system = (
        _SYSTEM.format(now=now.strftime("%A, %d.%m.%Y %H:%M"), tz=config.timezone)
        + runtime_settings.persona_block(settings)
        + _owner_block(config)
        + _owner_context(config)
    )

    def delegate(agent: str, task: str) -> str:
        runner = _AGENTS.get(agent)
        if runner is None:
            return f"Fehler: unbekannter Agent '{agent}'"
        logger.info("Delegiere an %s: %s", agent, task[:120])
        return runner(config, task)

    messages = [
        *_history(config, text, runtime_settings.history_limit(settings)),
        {"role": "user", "content": text},
    ]
    reply = run_tool_loop(
        config, runtime_settings.orchestrator_model(config, settings), system, messages,
        _TOOLS, {"delegate": delegate}, max_rounds=4,
    )
    return reply or "🤔 Da ist keine Antwort entstanden – versuch es bitte nochmal."

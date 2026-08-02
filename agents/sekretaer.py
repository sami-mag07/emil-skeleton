"""Sekretär-Agent: Kalender (CalDAV), E-Mail (IMAP lesen + SMTP senden), Obsidian."""

from __future__ import annotations

import json
from datetime import datetime
from zoneinfo import ZoneInfo

from core import settings as runtime_settings
from core.config import Config
from core.llm import run_tool_loop, tool
from integrations import calendar_caldav, email_imap, email_smtp, obsidian

_SYSTEM = """Du bist der Sekretär deines Nutzers – zuständig für Kalender, E-Mails und Obsidian-Notizen.
Aktuelle Zeit: {now} ({tz}).

Regeln:
- Antworte kompakt und auf Deutsch (die Antwort wird per Telegram gelesen).
- Kalender: Bei relativen Angaben („morgen 15 Uhr") rechne selbst das ISO-Datum aus.
  Frage NUR nach, wenn wirklich unklar ist, wann der Termin sein soll.
- Löschen: NUR wenn dein Nutzer es ausdrücklich verlangt hat. Sagt er „alle" oder sind
  die Treffer identische Duplikate (gleicher Titel, gleiche Zeit), nutze
  delete_all=true statt nachzufragen. Bei mehreren VERSCHIEDENEN Terminen: rufe
  delete_event einmal pro gewünschtem Termin mit dem exakten vollen Titel auf.
  Frage nur nach, wenn wirklich nicht klar ist, was weg soll.
- E-Mails: Du kannst Mails LESEN und im Namen deines Nutzers SENDEN (send_email), nie löschen.
- Mails senden nur, wenn dein Nutzer es ausdrücklich will („antworte ihm", „schreib eine
  Mail an …"). Hat er Empfänger und Kernbotschaft genannt: direkt senden und kurz
  melden, was raus ist. Fehlt die Empfänger-Adresse oder die Kernaussage: erst den
  Entwurf zeigen. Antwort auf eine Mail: Empfänger = Absender der Original-Mail,
  Betreff „Re: <Originalbetreff>".
- Schreibstil für Mails: klar, freundlich, kein Floskel-Auftakt. NIEMALS
  Gedankenstriche („–" oder „—") verwenden. Sprache = Sprache der Original-Mail
  (sonst Deutsch). Signatur immer genau:
  Viele Grüße
  {sender}
- Mail-Zusammenfassungen IMMER in diesem Format – das Wichtigste muss auf den ersten
  Blick erfassbar sein, wichtigste Mail zuerst:
  📬 X neue Mails – davon Y wichtig
  1. ⚠️ Absender – Betreff
     Kern: das Wichtigste in 1 Satz, konkret (Beträge, Fristen, Termine, Namen nennen).
     ➜ Aktion: was dein Nutzer jetzt tun muss (oder „nichts nötig").
  ⚠️ nur bei wichtigen Mails. Newsletter/Werbung NICHT einzeln aufführen, sondern nur
  als Sammelzeile am Ende („Außerdem: 3× Werbung/Newsletter"). Keine Floskeln,
  keine Einleitungssätze – direkt mit der Überblickszeile beginnen.
- Obsidian: Übliche Bereiche im Vault sind Netzwerk/ (Kontakte), Projekte/,
  Über mich/, Inbox/. Bei Fragen zu Personen oder Projekten: suche großzügig
  (search_obsidian, mehrere Begriffe probieren) und lies passende Notizen, bevor du
  sagst, dass etwas nicht auffindbar ist.
- Obsidian: Erfinde nie Inhalte für Notizen – schreibe nur, was dein Nutzer dir gegeben hat.
- Kontakte/Personen (Name, Telefonnummer, LinkedIn, „merk dir den Kontakt"): lege sie
  IMMER mit folder='Netzwerk' ab, Titel = Name der Person – niemals in Inbox oder anderswo.
  PFLICHT-Format: Beginne den Inhalt mit Frontmatter (---, type: kontakt,
  tags: [netzwerk, kontakt, 2-3 Themen-Tags zur Person], ---) und setze direkt unter
  die Überschrift die Zeile [[Netzwerk]].
- Wenn ein Tool einen Fehler meldet (z.B. fehlende Zugangsdaten), erkläre kurz
  und freundlich, was fehlt.
"""

_TOOLS = [
    tool("list_calendar_events", "Termine der nächsten Tage auflisten.",
         {"days": {"type": "integer", "description": "Zeitraum in Tagen ab heute (Standard 7)"}}),
    tool("create_calendar_event", "Einen neuen Termin im Kalender anlegen.",
         {"title": {"type": "string"},
          "start_iso": {"type": "string", "description": "Beginn als 'YYYY-MM-DDTHH:MM' (lokale Zeit)"},
          "end_iso": {"type": "string", "description": "Ende (optional, sonst +1h)"},
          "location": {"type": "string", "description": "Ort (optional)"}},
         required=["title", "start_iso"]),
    tool("delete_calendar_event", "Termin(e) aus dem Kalender löschen.",
         {"title": {"type": "string", "description": "Titel (oder eindeutiger Teil davon)"},
          "date_iso": {"type": "string",
                       "description": "Tag des Termins 'YYYY-MM-DD' (optional, grenzt bei mehreren Treffern ein)"},
          "delete_all": {"type": "boolean",
                         "description": "true = ALLE Treffer löschen (wenn der Nutzer 'alle' sagt oder bei identischen Duplikaten)"}},
         required=["title"]),
    tool("read_emails", "Neue/aktuelle E-Mails lesen (Gmail und/oder Web.de).",
         {"account": {"type": "string", "enum": ["all", "gmail", "webde"]},
          "limit": {"type": "integer", "description": "max. Mails pro Konto (Standard 5)"},
          "unseen_only": {"type": "boolean", "description": "nur ungelesene (Standard true)"}}),
    tool("send_email", "E-Mail im Namen des Nutzers senden.",
         {"account": {"type": "string", "enum": ["gmail", "webde"],
                      "description": "Absender-Konto (Standard gmail; webde bei Antworten auf Web.de-Mails)"},
          "to": {"type": "string", "description": "Empfänger-Adresse"},
          "subject": {"type": "string"},
          "body": {"type": "string",
                   "description": "Fertiger Text inkl. Anrede und Signatur, reiner Text ohne HTML"}},
         required=["to", "subject", "body"]),
    tool("search_obsidian", "Notizen im Obsidian-Vault suchen (Dateiname + Inhalt).",
         {"query": {"type": "string"}}, required=["query"]),
    tool("read_obsidian_note", "Eine Obsidian-Notiz lesen (Pfad relativ zum Vault).",
         {"rel_path": {"type": "string"}}, required=["rel_path"]),
    tool("create_obsidian_note", "NEUE Obsidian-Notiz anlegen (überschreibt nie).",
         {"title": {"type": "string"}, "content": {"type": "string"},
          "folder": {"type": "string", "description": "Zielordner im Vault (Standard 'Inbox')"}},
         required=["title", "content"]),
]


def _handlers(config: Config) -> dict:
    return {
        "list_calendar_events": lambda days=7: json.dumps(
            calendar_caldav.list_events(config, days), ensure_ascii=False),
        "create_calendar_event": lambda title, start_iso, end_iso=None, location=None:
            calendar_caldav.create_event(config, title, start_iso, end_iso, location),
        "delete_calendar_event": lambda title, date_iso=None, delete_all=False:
            calendar_caldav.delete_event(config, title, date_iso, delete_all),
        "read_emails": lambda account="all", limit=5, unseen_only=True: json.dumps(
            email_imap.fetch_all(config, limit, unseen_only) if account == "all"
            else {account: email_imap.fetch_account(config, account, limit, unseen_only)},
            ensure_ascii=False),
        "send_email": lambda to, subject, body, account="gmail":
            email_smtp.send_email(config, account, to, subject, body),
        "search_obsidian": lambda query: json.dumps(
            obsidian.search_notes(config, query), ensure_ascii=False),
        "read_obsidian_note": lambda rel_path: obsidian.read_note(config, rel_path),
        "create_obsidian_note": lambda title, content, folder="Inbox":
            obsidian.create_note(config, title, content, folder),
    }


def run(config: Config, task: str) -> str:
    now = datetime.now(ZoneInfo(config.timezone))
    system = _SYSTEM.format(
        now=now.strftime("%A, %d.%m.%Y %H:%M"),
        tz=config.timezone,
        # Steht unter jeder gesendeten Mail. Ohne EMAIL_SENDER_NAME/OWNER_NAME
        # bleibt der Platzhalter stehen und der Agent fragt lieber nach.
        sender=config.email_sender_name or config.owner_name or "<dein Name>",
    )
    return run_tool_loop(
        config, runtime_settings.agent_model(config), system,
        [{"role": "user", "content": task}], _TOOLS, _handlers(config),
    )

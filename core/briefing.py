"""Morgen-Briefing: heutige Termine + neue Mails + offene To-dos + fällige Rechnungen.

Alles daran stellt der Nutzer im Dashboard ein (settings.json, Karte „Morgen-Briefing"):
welche Sektionen drinstehen (briefing_calendar / briefing_emails / briefing_todos /
briefing_invoices), wie ausführlich (briefing_detail), über wie viele Tage die
Termine gehen (briefing_cal_days), wie viele Mails/To-dos maximal gelistet werden
und ob Newsletter & Zahlungsbelege rausgefiltert werden (briefing_mail_filter).
Leere Sektionen werden weggelassen.

Bewusst ohne LLM gebaut (deterministisch & kostenlos), die Daten sprechen für sich.
Blockierend, über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

from core import email_watch, parcels
from core import settings as runtime_settings
from core.config import Config
from db import store
from integrations import calendar_caldav, email_imap

logger = logging.getLogger(__name__)

_FETCH_MAX = 15  # so viele Mails holen wir, gefiltert wird danach

# Absender, die im Briefing nichts verloren haben: dieselben Muster, die auch der
# E-Mail-Wächter still bzw. gar nicht behandelt, plus typische Newsletter-Adressen.
_MAIL_NOISE = email_watch.QUIET_SENDERS + email_watch.IGNORE_SENDERS + (
    "newsletter", "no-reply", "noreply", "nicht-antworten", "mailer-daemon",
    "notification", "notifications", "marketing", "info@stagepool",
)

_WEEKDAYS = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")
_WEEKDAYS_SHORT = ("Mo", "Di", "Mi", "Do", "Fr", "Sa", "So")

_SUBJECT_MAX = 60
_TITLE_MAX = 42


def _mail_ts(mail: dict) -> datetime:
    """Datum der Mail zum Sortieren; unparsebar = ganz nach hinten."""
    try:
        dt = parsedate_to_datetime(mail.get("date", ""))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except (TypeError, ValueError):
        return datetime(1970, 1, 1, tzinfo=timezone.utc)


def _cut(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _sender(mail: dict) -> str:
    """Klarname des Absenders, ohne Adresse und Anführungszeichen."""
    raw = (mail.get("from") or "").split("<")[0].strip().strip('"').strip()
    return _cut(raw or (mail.get("from") or "Unbekannt"), 28)


def _load_events(config: Config, days: int) -> list[dict]:
    return calendar_caldav.list_events(config, days=days)


def _filter_mails(mails: list[dict], s: dict) -> list[dict]:
    if s.get("briefing_mail_filter", True):
        # Massenmails (Abmelde-Header) plus die bekannten Beleg-/Werbe-Absender.
        mails = [m for m in mails
                 if not m.get("bulk")
                 and not any(n in (m.get("from") or "").lower() for n in _MAIL_NOISE)]
    return sorted(mails, key=_mail_ts, reverse=True)


def _load_mails(config: Config, s: dict) -> list[dict]:
    accounts = email_imap.fetch_all(config, limit=_FETCH_MAX, unseen_only=True)
    mails = [m for r in accounts.values() if r.get("ok") for m in r["mails"]]
    return _filter_mails(mails, s)


def _event_line(ev: dict, with_location: bool) -> str:
    """Ein Termin als „09:00 Titel" (ganztägig ohne Uhrzeit)."""
    title = _cut(ev.get("title") or "(ohne Titel)", _TITLE_MAX)
    line = f"{title} (ganztägig)" if ev.get("all_day") else f"{ev.get('time') or ''} {title}".strip()
    if with_location and ev.get("location"):
        line += f" ({_cut(ev['location'], 40)})"
    return line


def _day_label(date_iso: str, today: datetime) -> str:
    """„Heute" / „Morgen" / „Mi 29.07." für einen Termintag."""
    try:
        day = datetime.strptime(date_iso, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return date_iso or ""
    delta = (day - today.date()).days
    if delta <= 0:
        return "Heute"
    if delta == 1:
        return "Morgen"
    return f"{_WEEKDAYS_SHORT[day.weekday()]} {day.strftime('%d.%m.')}"


def _group_by_day(events: list[dict], today: datetime) -> list[tuple[str, list[dict]]]:
    """Termine in der Reihenfolge ihres Tages gruppieren."""
    groups: list[tuple[str, list[dict]]] = []
    for ev in events:
        label = _day_label(ev.get("date", ""), today)
        if groups and groups[-1][0] == label:
            groups[-1][1].append(ev)
        else:
            groups.append((label, [ev]))
    return groups


def _header(s: dict, today: datetime, owner_name: str = "") -> str:
    datum = f"{_WEEKDAYS[today.weekday()]}, {today.strftime('%d.%m.%Y')}"
    if not s.get("briefing_greeting", True):
        return datum
    if s.get("briefing_detail", "kompakt") == "ultrakurz" or not owner_name:
        return f"Guten Morgen. {datum}"
    return f"Guten Morgen {owner_name}. {datum}"


# ------------------------------------------------------------------ Sektionen

def _calendar_part(s: dict, events: list[dict] | None, today: datetime, detail: str) -> str:
    if events is None:
        return "Kalender nicht erreichbar."
    if not events:
        return "Keine Termine." if detail == "ultrakurz" else "Heute nichts im Kalender."

    with_loc = bool(s.get("briefing_cal_location", False))
    groups = _group_by_day(events, today)

    if detail == "ausfuehrlich":
        lines = []
        for label, evs in groups:
            for e in evs:
                zeit = "ganztägig" if e.get("all_day") else (e.get("time") or "")
                text = " ".join(p for p in (label, zeit, e.get("title") or "(ohne Titel)") if p)
                if e.get("location"):
                    text += f" ({e['location']})"
                lines.append("  • " + text)
        return "Termine:\n" + "\n".join(lines)

    if detail == "ultrakurz":
        heute = [e for label, evs in groups if label == "Heute" for e in evs]
        rest = sum(len(evs) for label, evs in groups if label != "Heute")
        if heute:
            out = "Termine: " + ", ".join(_event_line(e, False) for e in heute)
            return out + (f", danach {rest} weitere." if rest else "")
        if rest:
            return f"Heute keine Termine, danach {rest}."
        return "Keine Termine."

    # kompakt: heutiger Tag als Liste, jeder weitere Tag als eine Zeile
    blocks = []
    for label, evs in groups:
        if label == "Heute":
            blocks.append("Heute\n" + "\n".join(_event_line(e, with_loc) for e in evs))
        else:
            blocks.append(f"{label}: " + ", ".join(_event_line(e, False) for e in evs))
    return "\n\n".join(blocks)


def _mail_part(s: dict, mails: list[dict], detail: str) -> str:
    limit = int(s.get("briefing_mail_max", 3))
    if not mails:
        return ""
    if limit <= 0 or detail == "ultrakurz":
        namen = ", ".join(_sender(m) for m in mails[: max(limit, 3)])
        return f"Mails ({len(mails)}): {namen}" if limit else f"{len(mails)} neue Mails."
    lines = [f"{_sender(m)}: {_cut(m.get('subject') or '(kein Betreff)', _SUBJECT_MAX)}"
             for m in mails[:limit]]
    extra = len(mails) - limit
    if extra > 0:
        lines.append(f"und {extra} weitere.")
    return f"Mails ({len(mails)})\n" + "\n".join(lines)


def _todo_part(s: dict, todos: list[dict], detail: str) -> str:
    limit = int(s.get("briefing_todo_max", 3))
    if not todos:
        return ""
    if limit <= 0 or detail == "ultrakurz":
        return f"To-dos: {len(todos)} offen"
    lines = [f"{t['id']}. {_cut(t['text'], _SUBJECT_MAX)}" for t in todos[:limit]]
    extra = len(todos) - limit
    if extra > 0:
        lines.append(f"und {extra} weitere.")
    return f"To-dos ({len(todos)} offen)\n" + "\n".join(lines)


def _task_part(s: dict, tasks: list[dict], detail: str) -> str:
    """Offene Vorschläge des Managers; Events bleiben draußen, die stehen im Kalender."""
    tasks = [t for t in tasks if t.get("kind") != "event"]
    limit = int(s.get("briefing_task_max", 3))
    if not tasks:
        return ""
    if limit <= 0 or detail == "ultrakurz":
        return f"Tasks: {len(tasks)} offen"
    lines = [f"{t['id']}. {_cut(t.get('title') or '', _SUBJECT_MAX)}" for t in tasks[:limit]]
    extra = len(tasks) - limit
    if extra > 0:
        lines.append(f"und {extra} weitere.")
    return f"Tasks ({len(tasks)} offen)\n" + "\n".join(lines)


def _parcel_part(parcels_open: list[dict], detail: str) -> str:
    """Pakete, die gerade unterwegs sind (zugestellte meldet Emil sofort)."""
    if not parcels_open:
        return ""
    if detail == "ultrakurz":
        return f"Pakete: {len(parcels_open)} unterwegs"
    lines = [f"{parcels.carrier_name(p['carrier'])} {parcels.STATUS_TEXT.get(p['status'], p['status'])}"
             + (f" ({_cut(p['merchant'], 24)})" if p.get("merchant") else "")
             for p in parcels_open[:3]]
    extra = len(parcels_open) - 3
    if extra > 0:
        lines.append(f"und {extra} weitere.")
    return f"Pakete ({len(parcels_open)})\n" + "\n".join(lines)


def _invoice_part(invoices: list[dict], detail: str) -> str:
    if not invoices:
        return ""
    if detail == "ultrakurz":
        summe = ", ".join(f"{i['vendor']} {i['amount']} {i['currency']}" for i in invoices[:3])
        return f"Rechnungen fällig ({len(invoices)}): {summe}"
    lines = [f"#{i['id']} {i['vendor']}: {i['amount']} {i['currency']} (fällig {i['due_date']})"
             for i in invoices]
    return "Fällige Rechnungen\n" + "\n".join(lines)


# --------------------------------------------------------- Beispiel-Datensatz

def sample_data(config: Config) -> dict:
    """Feste Beispieldaten für die Dashboard-Vorschau.

    Damit kostet ein Blick auf die Einstellungen weder IMAP- noch CalDAV-Abfragen;
    die Termine sind relativ zum heutigen Tag, damit „Heute/Morgen" stimmt.
    """
    tz = ZoneInfo(config.timezone)
    heute = datetime.now(tz).date()
    tag = lambda n: (heute + timedelta(days=n)).strftime("%Y-%m-%d")  # noqa: E731

    return {
        "events": [
            {"title": "Team-Call", "location": "Videokonferenz",
             "date": tag(0), "time": "09:30", "all_day": False},
            {"title": "Zahnarzt", "location": "Hauptstraße 12",
             "date": tag(0), "time": "14:00", "all_day": False},
            {"title": "Meetup: KI in der Praxis", "location": "Coworking Space",
             "date": tag(1), "time": "19:00", "all_day": False},
            {"title": "Abgabe Projektarbeit", "location": "",
             "date": tag(2), "time": None, "all_day": True},
        ],
        "mails": [
            {"from": "Alex Beispiel <alex@example.com>", "subject": "Wochenende am See, passt Samstag?",
             "date": "", "bulk": False},
            {"from": "Kundenbetreuung <kontakt@example.com>",
             "subject": "Rückfrage zu eurem Angebot", "date": "", "bulk": False},
            {"from": "Sekretariat <sekretariat@example.org>",
             "subject": "Termin Zeugnisvergabe", "date": "", "bulk": False},
            {"from": "Zahlungsdienst <service@example.com>",
             "subject": "Beleg für Ihre Zahlung", "date": "", "bulk": False},
            {"from": "Newsletter <news@example.com>",
             "subject": "Highlights der Woche", "date": "", "bulk": True},
        ],
        "todos": [
            {"id": 3, "text": "Nebenprojekt voranbringen"},
            {"id": 5, "text": "Eigenes Portfolio anfertigen"},
            {"id": 8, "text": "Frontend optimieren"},
            {"id": 9, "text": "Steuerunterlagen sortieren"},
        ],
        "tasks": [
            {"id": 63, "kind": "task", "title": "Portfolio: Bilder final auswählen"},
            {"id": 62, "kind": "task", "title": "Hosting-Projekt anlegen und Domain verbinden"},
            {"id": 61, "kind": "event", "title": "Meetup (Event, steht im Kalender)"},
        ],
        "invoices": [
            {"id": 4, "vendor": "Hosting-Anbieter", "amount": "12,00", "currency": "EUR",
             "due_date": heute.strftime("%Y-%m-%d")},
        ],
        "parcels": [
            {"carrier": "dhl", "status": "unterwegs", "merchant": "Onlineshop"},
            {"carrier": "hermes", "status": "abholbereit", "merchant": "Marktplatz"},
        ],
    }


# --------------------------------------------------------------------- Aufbau

def build_briefing(config: Config, s: dict | None = None, data: dict | None = None) -> str:
    """Briefing bauen. Mit `data` (siehe sample_data) ohne jede echte Abfrage."""
    if s is None:
        s = runtime_settings.load(config)
    detail = s.get("briefing_detail", "kompakt")
    tz = ZoneInfo(config.timezone)
    today = datetime.now(tz)
    parts = [_header(s, today, config.owner_name)]
    days = max(1, int(s.get("briefing_cal_days", 2)))

    if s.get("briefing_calendar", True):
        if data is not None:
            grenze = (today.date() + timedelta(days=days - 1)).strftime("%Y-%m-%d")
            events = [e for e in data["events"] if e["date"] <= grenze]
        else:
            try:
                events = _load_events(config, days)
            except Exception as e:
                logger.warning("Briefing: Kalender nicht lesbar: %s", e)
                events = None
        parts.append(_calendar_part(s, events, today, detail))

    if s.get("briefing_emails", True):
        try:
            mails = _filter_mails(data["mails"], s) if data is not None else _load_mails(config, s)
            parts.append(_mail_part(s, mails, detail))
        except Exception as e:
            logger.warning("Briefing: Mails nicht lesbar: %s", e)

    if s.get("briefing_todos", False):
        try:
            todos = data["todos"] if data is not None else store.list_todos(config.db_path)
            parts.append(_todo_part(s, todos, detail))
        except Exception:
            logger.exception("Briefing: To-dos nicht lesbar")

    if s.get("briefing_tasks", False):
        try:
            tasks = data["tasks"] if data is not None else store.list_tasks(config.db_path)
            parts.append(_task_part(s, tasks, detail))
        except Exception:
            logger.exception("Briefing: Tasks nicht lesbar")

    if s.get("briefing_parcels", True):
        try:
            offen = data["parcels"] if data is not None else store.list_parcels(config.db_path)
            parts.append(_parcel_part(offen, detail))
        except Exception:
            logger.exception("Briefing: Pakete nicht lesbar")

    if s.get("briefing_invoices", True):
        try:
            heute_iso = today.strftime("%Y-%m-%d")
            alle = data["invoices"] if data is not None else store.list_invoices(config.db_path)
            due = [i for i in alle if i["due_date"] and i["due_date"] <= heute_iso]
            parts.append(_invoice_part(due, detail))
        except Exception:
            logger.exception("Briefing: Rechnungen nicht lesbar")

    parts = [p for p in parts if p]
    if len(parts) == 1:
        parts.append("Nichts Neues. Genieß den Morgen.")
    return ("\n".join(parts) if detail == "ultrakurz" else "\n\n".join(parts))

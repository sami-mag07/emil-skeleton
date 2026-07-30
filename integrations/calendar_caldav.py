"""Apple/iCloud-Kalender über CalDAV: Termine lesen und anlegen.

Blockierend – im Bot über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from core.config import Config

logger = logging.getLogger(__name__)


class CalendarError(Exception):
    pass


def _calendar(config: Config):
    if not (config.caldav_username and config.caldav_app_password):
        raise CalendarError(
            "Kalender nicht konfiguriert (CALDAV_USERNAME/CALDAV_APP_PASSWORD fehlen)."
        )
    import caldav

    client = caldav.DAVClient(
        url=config.caldav_url,
        username=config.caldav_username,
        password=config.caldav_app_password,
    )
    principal = client.principal()
    calendars = principal.calendars()
    if not calendars:
        raise CalendarError("Keine Kalender im Account gefunden.")
    if config.caldav_calendar_name:
        for cal in calendars:
            if str(cal.name).strip().lower() == config.caldav_calendar_name.strip().lower():
                return cal
        raise CalendarError(
            f"Kalender '{config.caldav_calendar_name}' nicht gefunden. "
            f"Vorhanden: {', '.join(str(c.name) for c in calendars)}"
        )
    return calendars[0]


def list_events(config: Config, days: int = 7) -> list[dict]:
    """Termine von heute bis in `days` Tagen, chronologisch."""
    tz = ZoneInfo(config.timezone)
    start = datetime.now(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    end = start + timedelta(days=days)

    cal = _calendar(config)
    events = []
    for ev in cal.search(start=start, end=end, event=True, expand=True):
        try:
            comp = ev.icalendar_component
            dtstart = comp.get("dtstart").dt
            summary = str(comp.get("summary", "(ohne Titel)"))
            location = str(comp.get("location", "") or "")
            if isinstance(dtstart, datetime):
                local = dtstart.astimezone(tz)
                when = local.strftime("%a %d.%m. %H:%M")
                date_iso, time_str, all_day = local.strftime("%Y-%m-%d"), local.strftime("%H:%M"), False
            else:  # ganztägig (date)
                when = dtstart.strftime("%a %d.%m.") + " (ganztägig)"
                date_iso, time_str, all_day = dtstart.strftime("%Y-%m-%d"), None, True
            events.append({"when": when, "title": summary, "location": location,
                           "date": date_iso, "time": time_str, "all_day": all_day,
                           "sort": str(dtstart)})
        except Exception:
            logger.exception("Konnte Termin nicht parsen")
    events.sort(key=lambda e: e["sort"])
    for e in events:
        e.pop("sort", None)
    return events


def create_event(
    config: Config,
    title: str,
    start_iso: str,
    end_iso: str | None = None,
    location: str | None = None,
) -> str:
    """Termin anlegen. start_iso/end_iso im Format 'YYYY-MM-DDTHH:MM' (lokale Zeit)."""
    tz = ZoneInfo(config.timezone)
    start = datetime.fromisoformat(start_iso)
    if start.tzinfo is None:
        start = start.replace(tzinfo=tz)
    if end_iso:
        end = datetime.fromisoformat(end_iso)
        if end.tzinfo is None:
            end = end.replace(tzinfo=tz)
    else:
        end = start + timedelta(hours=1)

    cal = _calendar(config)

    # Duplikat-Schutz: gleicher Titel zur gleichen Startzeit existiert schon -> nichts anlegen
    day0 = start.replace(hour=0, minute=0, second=0, microsecond=0)
    try:
        for ev in cal.search(start=day0, end=day0 + timedelta(days=1), event=True):
            comp = ev.icalendar_component
            existing = str(comp.get("summary", "")).strip().lower()
            dtstart = comp.get("dtstart").dt
            if existing == title.strip().lower() and isinstance(dtstart, datetime) \
                    and dtstart.astimezone(tz) == start:
                return (f"Termin „{title}“ am {start.strftime('%d.%m.%Y um %H:%M')} Uhr "
                        "existiert bereits, nichts Neues angelegt.")
    except Exception:
        logger.exception("Duplikat-Prüfung fehlgeschlagen – lege Termin trotzdem an")

    cal.save_event(dtstart=start, dtend=end, summary=title, location=location or None)
    logger.info("Termin angelegt: %s @ %s", title, start)
    return f"Termin angelegt: „{title}“ am {start.strftime('%d.%m.%Y um %H:%M')} Uhr"


def _match_events(cal, tz: ZoneInfo, title: str, date_iso: str | None) -> list[tuple]:
    """Events per Titel-Teilstring finden -> [(caldav-Event, Anzeigetext, sort-key)]."""
    if date_iso:
        day = datetime.fromisoformat(date_iso[:10]).replace(tzinfo=tz)
        start, end = day.replace(hour=0, minute=0), day.replace(hour=0, minute=0) + timedelta(days=1)
    else:
        # Ohne Datum großzügig suchen – auch vergangene Termine sind löschbar
        start = datetime.now(tz) - timedelta(days=30)
        end = datetime.now(tz) + timedelta(days=90)

    q = title.strip().lower()
    matches = []
    for ev in cal.search(start=start, end=end, event=True):
        try:
            comp = ev.icalendar_component
            summary = str(comp.get("summary", ""))
            if q not in summary.lower():
                continue
            dtstart = comp.get("dtstart").dt
            if isinstance(dtstart, datetime):
                when = dtstart.astimezone(tz).strftime("%a %d.%m.%Y %H:%M")
            else:
                when = dtstart.strftime("%a %d.%m.%Y") + " (ganztägig)"
            matches.append((ev, f"„{summary}“ am {when}", str(dtstart), summary))
        except Exception:
            logger.exception("Konnte Termin beim Suchen nicht parsen")
    matches.sort(key=lambda m: m[2])
    # Exakte Titel-Treffer bevorzugen: "Rick Owens Store" soll nicht auch
    # "Besuch im Rick Owens Store" erwischen, wenn es den exakten Titel gibt
    exact = [m for m in matches if m[3].strip().lower() == title.strip().lower()]
    return exact or matches


def delete_event(
    config: Config, title: str, date_iso: str | None = None, delete_all: bool = False,
) -> str:
    """Termin per Titel löschen; date_iso 'YYYY-MM-DD' grenzt den Tag ein.

    Bei mehreren Treffern wird ohne delete_all nichts gelöscht, sondern die
    Kandidaten aufgelistet. delete_all=True löscht ALLE Treffer auf einmal –
    nötig für identische Duplikate, die sich per Datum nicht unterscheiden lassen.
    """
    tz = ZoneInfo(config.timezone)
    cal = _calendar(config)
    matches = _match_events(cal, tz, title, date_iso)

    if not matches:
        window = f"am {date_iso}" if date_iso else "im Zeitraum -30 bis +90 Tage"
        return f"Kein Termin mit „{title}“ {window} gefunden."

    if delete_all or len(matches) == 1:
        deleted = []
        for ev, label, _, _ in matches:
            ev.delete()
            deleted.append(label)
            logger.info("Termin gelöscht: %s", label)
        if len(deleted) == 1:
            return f"Termin gelöscht: {deleted[0]}"
        return f"{len(deleted)} Termine gelöscht:\n" + "\n".join(f"- {d}" for d in deleted)

    listing = "\n".join(f"- {label}" for _, label, _, _ in matches[:10])
    return ("Mehrere Treffer, nichts gelöscht:\n" + listing +
            "\nHinweis: delete_all=true löscht alle diese Treffer auf einmal "
            "(auch identische Duplikate); date_iso grenzt auf einen Tag ein.")

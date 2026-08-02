"""Abgleich: Events, für die der Nutzer angemeldet ist, in den iCloud-Kalender.

Quelle ist der persönliche Luma-Feed (siehe integrations/luma.py). Läuft
regelmäßig im Hintergrund und beim Klick auf „Jetzt abgleichen" im Dashboard.

Was schon übernommen wurde, steht in der Tabelle synced_events. Ändert der
Gastgeber die Uhrzeit, wird der alte Termin gelöscht und neu angelegt, damit
nicht zwei Einträge im Kalender stehen.

Blockierend, über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
from datetime import datetime
from zoneinfo import ZoneInfo

from core import settings as runtime_settings
from core.config import Config
from db import store
from integrations import calendar_caldav, luma

logger = logging.getLogger(__name__)

_MAX_EVENTS = 50


def _datum(start_iso: str) -> str:
    return start_iso.split("T")[0]


def _zeile(event: dict) -> str:
    tag, zeit = event["start_iso"].split("T")
    d = tag.split("-")
    return f"{d[2]}.{d[1]}. {zeit} {event['title']}"


def sync(config: Config, s: dict | None = None) -> dict:
    """Feed holen und fehlende Termine anlegen.

    Rückgabe {"neu": [...], "verschoben": [...], "geprueft": int, "fehler": str|None}.
    """
    if s is None:
        s = runtime_settings.load(config)
    url = (s.get("luma_ical_url") or "").strip()
    if not url:
        return {"neu": [], "verschoben": [], "geprueft": 0, "fehler": "Keine Luma-URL hinterlegt."}

    events = luma.fetch_registrations(url, config.timezone)
    if not events:
        return {"neu": [], "verschoben": [], "geprueft": 0,
                "fehler": "Feed war leer oder nicht lesbar."}

    # Der Feed enthält auch die ganze Vergangenheit; die gehört nicht mehr in
    # den Kalender. Grenze ist Mitternacht heute, damit ein Event von heute
    # Morgen noch durchgeht.
    heute = datetime.now(ZoneInfo(config.timezone)).strftime("%Y-%m-%dT00:00")
    kommend = [e for e in events if e["start_iso"] >= heute]

    neu: list[str] = []
    verschoben: list[str] = []
    for event in kommend[:_MAX_EVENTS]:
        bekannt = store.synced_event(config.db_path, event["uid"])
        if bekannt and bekannt["start_iso"] == event["start_iso"]:
            continue
        try:
            if bekannt:
                # Zeit hat sich geändert: alten Eintrag entfernen, sonst steht
                # der Termin doppelt im Kalender.
                calendar_caldav.delete_event(config, bekannt["title"],
                                             _datum(bekannt["start_iso"]))
            calendar_caldav.create_event(
                config, event["title"], event["start_iso"],
                event["end_iso"], event.get("location") or None)
        except Exception:
            logger.exception("Luma-Termin konnte nicht eingetragen werden: %s", event["title"])
            continue
        store.mark_synced(config.db_path, event["uid"], event["title"], event["start_iso"])
        (verschoben if bekannt else neu).append(_zeile(event))

    return {"neu": neu, "verschoben": verschoben, "geprueft": len(kommend), "fehler": None}


def message(result: dict) -> str | None:
    """Kurze WhatsApp-Meldung, oder None wenn sich nichts getan hat."""
    teile = []
    if result["neu"]:
        teile.append("Neu in deinem Kalender:\n" + "\n".join(result["neu"]))
    if result["verschoben"]:
        teile.append("Verschoben:\n" + "\n".join(result["verschoben"]))
    return "\n\n".join(teile) if teile else None

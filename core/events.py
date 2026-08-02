"""Event-Erfassung: Screenshot (Instagram-Post/-Story, Flyer, Ticket) -> iCloud-Kalender.

Ablauf auf WhatsApp:
1. Der Nutzer schickt einen Screenshot eines Events. Vision liest den Text und
   extrahiert Titel, Datum, Uhrzeit, Ort. Kein Event -> None, der normale
   Dokument-Flow (Admin/Rechnung) übernimmt.
2. Steht in der Caption ein direkter Auftrag ("trag das ein"), wird der Termin
   sofort angelegt. Sonst merkt sich der Adapter das Event kurz (pending) und
   fragt nach; "Ja" oder ein Daumen hoch trägt ein, "Nein" verwirft.
3. Fehlt die Uhrzeit, wird 19:00 angenommen (steht in der Rückfrage dabei).
   Fehlt das Datum, fragt Emil danach; eine Antwort wie "28.07. um 19 Uhr"
   wird per apply_correction() übernommen.

Blockierende Funktionen über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import date, datetime, timedelta

from core import settings as runtime_settings
from core.config import Config
from core.llm import get_client

logger = logging.getLogger(__name__)

PENDING_TTL_SECONDS = 15 * 60  # so lange wartet ein Event auf die Bestätigung
DEFAULT_START_TIME = "19:00"
DEFAULT_DURATION_HOURS = 2

_EXTRACT_PROMPT = """Du siehst einen Screenshot. Ist das eine Event-Ankündigung
(Instagram-Post oder -Story, Flyer, Ticket, Einladung, Meetup-/Luma-Seite o.ä.)?
Lies ALLEN erkennbaren Text im Bild sorgfältig. Heute ist <HEUTE>.

Antworte NUR als JSON:
{"is_event": true/false, "title": "Name des Events", "date": "YYYY-MM-DD oder null",
 "start_time": "HH:MM oder null", "end_time": "HH:MM oder null",
 "location": "Ort/Adresse oder leer", "details": "1-2 Sätze: was für ein Event ist das"}

Fehlt das Jahr, nimm das nächste Datum in der Zukunft. Relative Angaben wie
"morgen" oder "Samstag" rechne von heute aus um.
Wenn es KEIN Event ist: {"is_event": false}"""

_DATE_RE = re.compile(r"\b(\d{1,2})\.(\d{1,2})(?:\.(\d{4}|\d{2}))?\b")
_TIME_RE = re.compile(r"\b(\d{1,2})(?::(\d{2}))?\s*uhr\b|\b(\d{1,2}):(\d{2})\b", re.I)
_DIRECT_RE = re.compile(r"\b(trag|trage|eintragen|einbuchen|buch|buche|kalender)\w*\b", re.I)

_YES = {"ja", "jo", "jap", "jep", "jup", "yes", "ok", "okay", "passt", "gerne",
        "ja bitte", "mach", "mach das", "eintragen", "trag ein", "daumen hoch"}
_NO = {"nein", "ne", "nö", "no", "nicht", "lass", "lass das", "verwerfen", "stop"}


def extract_event(config: Config, image: bytes, mime: str) -> dict | None:
    """Screenshot analysieren. None = kein Event."""
    if config.mock_llm:
        return None
    client = get_client(config)
    b64 = base64.b64encode(image).decode()
    prompt = _EXTRACT_PROMPT.replace("<HEUTE>", datetime.now().strftime("%A, %d.%m.%Y"))
    response = client.responses.create(
        model=runtime_settings.agent_model(config),
        input=[{"role": "user", "content": [
            {"type": "input_text", "text": prompt},
            {"type": "input_image", "image_url": f"data:{mime};base64,{b64}"},
        ]}],
    )
    raw = response.output_text.strip()
    if raw.startswith("```"):
        raw = raw[raw.find("{"): raw.rfind("}") + 1]
    try:
        info = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Event-Vision nicht parsebar: %s", raw[:200])
        return None
    if not info.get("is_event") or not str(info.get("title", "")).strip():
        return None
    return {
        "title": str(info.get("title", "")).strip()[:150],
        "date": _valid_date(info.get("date")),
        "start_time": _valid_time(info.get("start_time")),
        "end_time": _valid_time(info.get("end_time")),
        "location": str(info.get("location") or "").strip()[:200],
        "details": str(info.get("details") or "").strip()[:400],
        "ts": time.time(),
    }


def _valid_date(value) -> str | None:
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (TypeError, ValueError):
        return None


def _valid_time(value) -> str | None:
    match = re.fullmatch(r"(\d{1,2}):(\d{2})", str(value or "").strip())
    if not match or int(match.group(1)) > 23 or int(match.group(2)) > 59:
        return None
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def is_fresh(event: dict | None) -> bool:
    return bool(event) and (time.time() - event.get("ts", 0)) < PENDING_TTL_SECONDS


def wants_direct_entry(text: str) -> bool:
    """Caption wie "trag das ein" / "in den Kalender" = sofort anlegen."""
    return bool(_DIRECT_RE.search(text or ""))


def parse_confirmation(text: str) -> str | None:
    """"ja"/Daumen hoch -> 'yes', "nein" -> 'no', sonst None."""
    cleaned = (text or "").strip().lower().rstrip("!. ")
    if cleaned.rstrip("\U0001f3fb\U0001f3fc\U0001f3fd\U0001f3fe\U0001f3ff") == "\U0001f44d":
        return "yes"
    if cleaned in _YES:
        return "yes"
    if cleaned in _NO:
        return "no"
    return None


def apply_correction(event: dict, text: str) -> bool:
    """Datum/Uhrzeit aus einer Antwort wie "28.07. um 19 Uhr" übernehmen."""
    changed = False
    match = _DATE_RE.search(text or "")
    if match:
        day, month, year = int(match.group(1)), int(match.group(2)), match.group(3)
        year_num = int(year) + (2000 if year and len(year) == 2 else 0) if year else datetime.now().year
        try:
            parsed = date(year_num, month, day)
            if not year and parsed < date.today():
                parsed = date(year_num + 1, month, day)
            event["date"] = parsed.isoformat()
            changed = True
        except ValueError:
            pass
    match = _TIME_RE.search(text or "")
    if match:
        hour = int(match.group(1) or match.group(3))
        minute = int(match.group(2) or match.group(4) or 0)
        if hour <= 23 and minute <= 59:
            event["start_time"] = f"{hour:02d}:{minute:02d}"
            changed = True
    return changed


_WEEKDAYS = ["Mo", "Di", "Mi", "Do", "Fr", "Sa", "So"]


def summary_line(event: dict) -> str:
    parts = [event["title"]]
    if event.get("date"):
        day = date.fromisoformat(event["date"])
        parts.append(f"{_WEEKDAYS[day.weekday()]} {day.strftime('%d.%m.%Y')}")
        parts.append(event["start_time"] + " Uhr" if event.get("start_time")
                     else f"Uhrzeit unklar, ich nehme {DEFAULT_START_TIME}")
    else:
        parts.append("Datum nicht erkannt")
    if event.get("location"):
        parts.append(event["location"])
    return " · ".join(parts)


def save_event(config: Config, event: dict) -> str:
    """Termin in den iCloud-Kalender eintragen (Duplikat-Schutz in create_event)."""
    start_time = event.get("start_time") or DEFAULT_START_TIME
    start = datetime.fromisoformat(f"{event['date']}T{start_time}")
    if event.get("end_time"):
        end = datetime.fromisoformat(f"{event['date']}T{event['end_time']}")
        if end <= start:
            end += timedelta(days=1)  # Event geht über Mitternacht
    else:
        end = start + timedelta(hours=DEFAULT_DURATION_HOURS)
    try:
        from integrations import calendar_caldav

        return calendar_caldav.create_event(
            config, event["title"], start.strftime("%Y-%m-%dT%H:%M"),
            end.strftime("%Y-%m-%dT%H:%M"), event.get("location") or None,
        )
    except Exception:
        logger.exception("Event-Eintrag fehlgeschlagen: %s", event.get("title"))
        return ("Ich konnte den Termin gerade nicht anlegen (Kalender nicht "
                "erreichbar). Versuch es bitte gleich nochmal.")

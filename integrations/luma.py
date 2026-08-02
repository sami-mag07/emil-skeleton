"""Luma-Anbindung: angemeldete Events lesen und sich zu Events anmelden.

Zwei Wege, weil Luma keine offene Schnittstelle hat:

1. **iCal-Feed** (Hauptquelle): Luma bietet unter Settings → Calendar Sync eine
   persönliche Abo-URL mit genau den Events, für die man angemeldet ist. Die
   lesen wir regelmäßig und legen neue Termine im Kalender an. Zuverlässig,
   offiziell vorgesehen, kein Login nötig.
2. **Anmeldung** (optional): dafür gibt es keine öffentliche Schnittstelle. Wir
   rufen denselben Endpunkt auf wie der Browser, mit dem eigenen Session-Cookie
   aus der .env. Das kann brechen, wenn Luma etwas ändert. Events mit Freigabe
   durch den Gastgeber oder mit Warteliste werden trotzdem abgeschickt, das
   Ergebnis ist dann „beantragt" statt „angemeldet". Nicht möglich sind
   kostenpflichtige Events, geschlossene Anmeldungen und Formulare mit
   Pflichtfragen; die werden sauber zurückgemeldet statt geraten.

Blockierend, über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import httpx

from core.config import Config

logger = logging.getLogger(__name__)

_TIMEOUT = 20.0
_UA = "Mozilla/5.0 (Macintosh) PersonalAgent/1.0"
_API = "https://api.lu.ma"

# Antworten auf die Anmeldung, die keine Fehler sind, sondern Zustände.
REASON_TEXT = {
    "angemeldet": "Angemeldet.",
    "beantragt": "Anfrage ist raus, der Gastgeber muss dich noch freigeben.",
    "warteliste_eingetragen": "Auf die Warteliste gesetzt.",
    "genehmigung": "Der Gastgeber muss dich erst freigeben, das kann ich nicht für dich machen.",
    "kostenpflichtig": "Das Event kostet etwas, da musst du selbst durch die Bezahlung.",
    "warteliste": "Das Event ist voll, da geht nur die Warteliste.",
    "geschlossen": "Die Anmeldung ist zu.",
    "fragen": "Das Formular stellt Pflichtfragen, die will ich nicht für dich erfinden.",
    "schon_angemeldet": "Da warst du schon angemeldet.",
    "vom_mac": "Luma will die Anmeldung vom gewohnten Anschluss sehen. Ich habe sie an deinen Mac weitergereicht.",
    "cookie_abgelaufen": "Mein Luma-Zugang ist abgelaufen, ich brauche ein frisches Cookie.",
    "kein_cookie": "Für die Anmeldung fehlt mir noch dein Luma-Cookie in der .env.",
    "fehler": "Die Anmeldung hat nicht geklappt.",
}


# --------------------------------------------------------------- iCal-Parser

def _unfold(text: str) -> str:
    """RFC 5545: umgebrochene Zeilen beginnen mit Leerzeichen oder Tab."""
    return re.sub(r"\r?\n[ \t]", "", text.replace("\r\n", "\n"))


def _parse_dt(value: str, params: str, tz: ZoneInfo) -> tuple[str | None, bool]:
    """DTSTART/DTEND in lokale Zeit umrechnen.

    Rückgabe: ('YYYY-MM-DDTHH:MM', all_day). Luma liefert normalerweise UTC mit
    Z-Suffix; TZID und reine Datumswerte kommen bei ganztägigen Einträgen vor.
    """
    value = value.strip()
    if not value:
        return None, False
    if re.fullmatch(r"\d{8}", value):                      # ganztägig
        day = datetime.strptime(value, "%Y%m%d")
        return day.strftime("%Y-%m-%dT00:00"), True
    m = re.fullmatch(r"(\d{8}T\d{6})(Z?)", value)
    if not m:
        return None, False
    naive = datetime.strptime(m.group(1), "%Y%m%dT%H%M%S")
    if m.group(2) == "Z":
        aware = naive.replace(tzinfo=timezone.utc)
    else:
        tzid = re.search(r"TZID=([^:;]+)", params or "")
        try:
            aware = naive.replace(tzinfo=ZoneInfo(tzid.group(1))) if tzid else naive.replace(tzinfo=tz)
        except Exception:                                   # unbekannte Zeitzone
            aware = naive.replace(tzinfo=tz)
    return aware.astimezone(tz).strftime("%Y-%m-%dT%H:%M"), False


def _field(block: str, name: str) -> tuple[str, str]:
    """Wert und Parameter eines iCal-Feldes, z.B. DTSTART;TZID=Europe/Berlin:2026…"""
    m = re.search(rf"^{name}([^:\n]*):(.*)$", block, re.M)
    if not m:
        return "", ""
    return m.group(2).strip(), m.group(1)


def _unescape(value: str) -> str:
    return value.replace("\\n", " ").replace("\\,", ",").replace("\\;", ";").strip()


def parse_ical(text: str, timezone_name: str = "Europe/Berlin") -> list[dict]:
    """Events aus einem iCal-Feed. Abgesagte (STATUS:CANCELLED) fliegen raus."""
    tz = ZoneInfo(timezone_name)
    events: list[dict] = []
    for raw in _unfold(text).split("BEGIN:VEVENT")[1:]:
        block = raw.split("END:VEVENT")[0]
        if re.search(r"^STATUS:CANCELLED", block, re.M):
            continue
        title = _unescape(_field(block, "SUMMARY")[0])
        if not title:
            continue
        start_value, start_params = _field(block, "DTSTART")
        start_iso, all_day = _parse_dt(start_value, start_params, tz)
        if not start_iso:
            continue
        end_value, end_params = _field(block, "DTEND")
        end_iso, _ = _parse_dt(end_value, end_params, tz)
        if not end_iso:
            start_dt = datetime.strptime(start_iso, "%Y-%m-%dT%H:%M")
            end_iso = (start_dt + timedelta(hours=2)).strftime("%Y-%m-%dT%H:%M")
        uid = _field(block, "UID")[0] or f"{title}|{start_iso}"
        events.append({
            "uid": uid[:200],
            "title": title[:200],
            "start_iso": start_iso,
            "end_iso": end_iso,
            "all_day": all_day,
            "location": _unescape(_field(block, "LOCATION")[0])[:200],
            "url": _field(block, "URL")[0][:300],
        })
    events.sort(key=lambda e: e["start_iso"])
    return events


def fetch_registrations(ical_url: str, timezone_name: str = "Europe/Berlin") -> list[dict]:
    """Den persönlichen Luma-Feed laden und parsen. Leere Liste bei Problemen."""
    url = (ical_url or "").strip()
    if not url:
        return []
    if url.startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    try:
        r = httpx.get(url, timeout=_TIMEOUT, follow_redirects=True,
                      headers={"User-Agent": _UA})
        r.raise_for_status()
    except Exception as e:
        logger.warning("Luma-Feed nicht lesbar: %s", e)
        return []
    if "BEGIN:VCALENDAR" not in r.text:
        logger.warning("Luma-Feed enthält kein iCal, Antwort beginnt mit: %.60s", r.text)
        return []
    return parse_ical(r.text, timezone_name)


# ------------------------------------------------------------- Anmeldung

def event_slug(event_url: str) -> str:
    """„https://lu.ma/abc123?x=1" -> „abc123"."""
    m = re.search(r"lu\.ma/(?:e/)?([A-Za-z0-9_-]+)", event_url or "")
    return m.group(1) if m else ""


def _client(config: Config) -> httpx.Client:
    return httpx.Client(
        timeout=_TIMEOUT,
        follow_redirects=True,
        headers={"User-Agent": _UA, "Content-Type": "application/json",
                 "Cookie": config.luma_session_cookie},
    )


def event_info(config: Config, event_url: str) -> dict | None:
    """Rohdaten eines Events (inkl. registration_questions), oder None."""
    slug = event_slug(event_url)
    if not slug:
        return None
    try:
        with _client(config) as client:
            r = client.get(f"{_API}/event/get", params={"event_api_id": slug})
            return r.json() if r.status_code == 200 else None
    except Exception as e:
        logger.warning("Luma: Event nicht lesbar: %s", e)
        return None


def register(config: Config, event_url: str, answers: list[dict] | None = None) -> dict:
    """Den Nutzer zu einem Luma-Event anmelden.

    Rückgabe {"ok": bool, "reason": <Schlüssel aus REASON_TEXT>}. Ein Versuch,
    kein Retry: schlägt es fehl, bekommt der Nutzer den Link und entscheidet selbst.
    """
    if not config.luma_session_cookie:
        return {"ok": False, "reason": "kein_cookie"}
    slug = event_slug(event_url)
    if not slug:
        return {"ok": False, "reason": "fehler"}

    try:
        with _client(config) as client:
            info = client.get(f"{_API}/event/get", params={"event_api_id": slug})
            if info.status_code in (401, 403):
                return {"ok": False, "reason": "cookie_abgelaufen"}
            if info.status_code != 200:
                logger.warning("Luma: Event nicht lesbar (%s)", info.status_code)
                return {"ok": False, "reason": "fehler"}
            data = info.json()
            blocked = _blocked_reason(data, bool(answers))
            if blocked:
                return {"ok": False, "reason": blocked}

            event = data.get("event") or {}
            api_id = event.get("api_id") or data.get("api_id") or slug
            warteliste = bool(data.get("waitlist_active") or data.get("sold_out")
                              or (data.get("ticket_info") or {}).get("is_sold_out"))
            answer = client.post(
                f"{_API}/event/register",
                json=_register_payload(api_id, data, warteliste, answers),
                headers={"Origin": "https://lu.ma", "Referer": f"https://lu.ma/{slug}"})
            if answer.status_code in (401, 403):
                # Luma unterscheidet: Sitzung tot vs. Sitzung aus fremdem Netz.
                # Letzteres passiert immer, wenn der Server statt des eigenen Rechners fragt.
                if "verification" in answer.text.lower():
                    return {"ok": False, "reason": "vom_mac"}
                return {"ok": False, "reason": "cookie_abgelaufen"}
            if answer.status_code == 400 and "already registered" in answer.text.lower():
                return {"ok": True, "reason": "schon_angemeldet"}
            if answer.status_code >= 400:
                logger.warning("Luma-Anmeldung fehlgeschlagen (%s): %.200s",
                               answer.status_code, answer.text)
                return {"ok": False, "reason": "fehler"}
            return {"ok": True, "reason": _result_reason(answer, warteliste)}
    except Exception as e:
        logger.warning("Luma-Anmeldung nicht möglich: %s", e)
        return {"ok": False, "reason": "fehler"}


def _result_reason(answer, warteliste: bool) -> str:
    """Was ist wirklich passiert? Luma sagt es im Feld approval_status."""
    try:
        status = str((answer.json() or {}).get("approval_status", "")).lower()
    except Exception:
        status = ""
    if warteliste:
        return "warteliste_eingetragen"
    if "pending" in status or "requested" in status:
        return "beantragt"
    return "angemeldet"


def _register_payload(api_id: str, data: dict, warteliste: bool = False,
                      answers: list[dict] | None = None) -> dict:
    """Genau die Felder, die das Anmeldeformular von lu.ma schickt.

    Name und E-Mail bleiben leer: die Sitzung kennt den Nutzer, der Server füllt sie
    selbst. Bezahl- und Krypto-Felder sind bewusst alle null, damit wir nur
    kostenlose Standard-Tickets buchen (geprüft am 27.07.2026).
    """
    return {
        "name": None, "first_name": None, "last_name": None, "email": None,
        "event_api_id": api_id,
        "for_waitlist": warteliste,
        "payment_method": None, "payment_currency": None,
        "registration_answers": answers or [],
        "coupon_code": None, "token_gate_info": None,
        "eth_address_info": None, "phone_number": None, "solana_address_info": None,
        "expected_amount_cents": 0, "expected_amount_tax": 0, "currency": None,
        "event_invite_api_id": None,
        "ticket_type_to_selection": _ticket_selection(data),
        "solana_address": None, "solana_wallet_type": None, "opened_from": None,
    }


def _ticket_selection(data: dict) -> dict:
    """Das (kostenlose) Standard-Ticket auswählen, so wie es die Website tut."""
    for ticket in (data.get("ticket_types") or []):
        if isinstance(ticket, dict) and not ticket.get("is_hidden") and ticket.get("api_id"):
            return {ticket["api_id"]: {"count": 1, "amount": 0}}
    return {}


def _blocked_reason(data: dict, hat_antworten: bool = False) -> str | None:
    """Fälle, in denen eine automatische Anmeldung nicht funktionieren kann.

    Feldnamen aus der echten Antwort von api.lu.ma/event/get (geprüft 27.07.2026):
    ticket_info{require_approval,is_sold_out,price}, registration_availability,
    waitlist_active, registration_questions[].
    """
    if not isinstance(data, dict):
        return None
    info = data.get("ticket_info") or {}

    if str(data.get("registration_availability", "open")).lower() != "open":
        return "geschlossen"
    # Freigabe durch den Gastgeber und Warteliste sind KEIN Hindernis: das
    # Formular wird trotzdem abgeschickt, danach wartet man eben.
    if (info.get("price") or 0) or any(
            (t.get("cents") or 0) > 0 for t in (data.get("ticket_types") or [])
            if isinstance(t, dict)):
        return "kostenpflichtig"
    # Pflichtfragen sind nur ein Hindernis, wenn keine Antworten mitkommen.
    # Die baut core/signup.py aus dem Anmelde-Profil des Nutzers.
    if not hat_antworten and any(q.get("required") for q in (data.get("registration_questions") or [])
                                 if isinstance(q, dict)):
        return "fragen"
    return None


# ------------------------------------------------- Bestätigungsmails (Fallback)

_MAIL_HINTS = ("lu.ma", "luma")
_MAIL_CONFIRM = ("you're in", "you are in", "du bist dabei", "registriert",
                 "registration confirmed", "anmeldung bestätigt", "ticket")


def is_confirmation(mail: dict) -> bool:
    """Bestätigt diese Mail eine Luma-Anmeldung?"""
    sender = (mail.get("from") or "").lower()
    text = f"{mail.get('subject') or ''} {mail.get('snippet') or ''}".lower()
    if not any(h in sender for h in _MAIL_HINTS):
        return False
    return any(w in text for w in _MAIL_CONFIRM)


def event_from_mail(mail: dict) -> dict | None:
    """Event-URL aus einer Bestätigungsmail ziehen.

    Datum und Uhrzeit holen wir bewusst NICHT aus dem Mailtext: die stehen dort
    in wechselnden Formaten. Der iCal-Abgleich liefert sie sauber, diese Mail
    dient nur als Auslöser, sofort nachzuschauen.
    """
    text = f"{mail.get('subject') or ''} {mail.get('snippet') or ''}"
    slug = event_slug(text)
    if not slug:
        return None
    return {"url": f"https://lu.ma/{slug}", "title": (mail.get("subject") or "").strip()[:200]}

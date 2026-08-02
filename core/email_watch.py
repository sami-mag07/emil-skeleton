"""E-Mail-Wächter: neue Mails prüfen, Termine automatisch in den Kalender legen.

Läuft periodisch in der Hintergrund-Schleife des Bots. Findet das LLM in einer
neuen Mail einen konkreten Termin, wird er per CalDAV eingetragen und der Nutzer
bekommt eine kurze Benachrichtigung (Telegram und, falls aktiv, WhatsApp).

Alle Funktionen sind blockierend (synchron) – im Bot über asyncio.to_thread().
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from core import llm, parcels
from core import settings as runtime_settings
from core.config import Config
from db import store
from integrations import calendar_caldav, email_imap, luma

logger = logging.getLogger(__name__)

_MAX_SEEN = 500  # Gedächtnis-Obergrenze, älteste Einträge fliegen raus

# Absender, über die Emil NIE per WhatsApp benachrichtigt (sonst spammt er) —
# ihre Mails werden trotzdem gelesen und Finanz-Daten daraus verbucht.
# Beispielhafte Absender – an die eigenen Bank-/Zahlungsdienste anpassen.
QUIET_SENDERS = ("paypal", "sparkasse", "kontowecker", "ionos")

# Absender, die Emil komplett ignoriert (nicht mal lesen — reine Werbung).
# Bewusst spezifisch, damit echte Mails von Personen beim selben Anbieter durchkommen.
IGNORE_SENDERS = ("miro.com", "produkte.web.de", "team@web.de",
                   "mailings.web.de", "newsletter@web.de", "hinweis@web.de")

_SYSTEM = (
    "Du prüfst E-Mails für einen persönlichen Assistenten. Entscheide, ob die "
    "Mail einen KONKRETEN Termin für den Nutzer enthält (Datum und mindestens grobe "
    "Uhrzeit; Werbung/Newsletter zählen nicht). Antworte NUR mit JSON, ohne "
    "Markdown:\n"
    '{"hat_termin": false}\n'
    "oder\n"
    '{"hat_termin": true, "titel": "…", "start_iso": "YYYY-MM-DDTHH:MM", '
    '"end_iso": "YYYY-MM-DDTHH:MM oder null", "ort": "… oder null", '
    '"kurzinfo": "1 Satz, worum es geht"}'
)


def _state_path(config: Config) -> Path:
    return config.db_path.parent / "email_watch_seen.json"


def _load_seen(config: Config) -> list[str]:
    try:
        return json.loads(_state_path(config).read_text())
    except FileNotFoundError:
        return []
    except Exception:
        logger.exception("E-Mail-Wächter: Konnte Zustand nicht lesen – starte leer")
        return []


def _save_seen(config: Config, seen: list[str]) -> None:
    path = _state_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(seen[-_MAX_SEEN:]))


def _mail_key(account: str, mail: dict) -> str:
    raw = mail.get("id") or f"{mail.get('from')}|{mail.get('subject')}|{mail.get('date')}"
    return f"{account}:{hashlib.sha1(raw.encode()).hexdigest()}"


# --------------------------------------------- Finanz-Mails (PayPal, Sparkasse)
# Deterministisch per Regex — kein LLM, damit Beträge zuverlässig und ohne
# API-Kosten erfasst werden. Nur Mails mit klarem EUR-Betrag werden angefasst.

_AMOUNT_RE = re.compile(r"(\d{1,3}(?:\.\d{3})*,\d{2}|\d+[.,]\d{2})\s*(?:EUR|€)", re.I)
_PAYPAL_AN_RE = re.compile(r"\ban\s+(.{2,60}?)\s+(?:gesendet|gezahlt|bezahlt)", re.I)
_PAYPAL_AN_FALLBACK_RE = re.compile(r"\ban\s+(.{2,60}?)(?:[.;\n]|$)", re.I)


def _de_amount(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def extract_finance(db_path, mail: dict) -> str | None:
    """PayPal-Zahlungen und Sparkasse-Kontowecker-Mails erfassen.

    Rückgabe: Benachrichtigungstext, oder None wenn die Mail
    keine (eindeutige) Finanz-Mail ist.
    """
    sender = (mail.get("from") or "").lower()
    subject = (mail.get("subject") or "").strip()
    text = f"{subject}\n{mail.get('snippet') or ''}"
    low = text.lower()

    m = _AMOUNT_RE.search(text)
    if not m:
        return None
    amount = _de_amount(m.group(1))
    if amount <= 0:
        return None

    if "paypal" in sender:
        if any(w in low for w in ("geld erhalten", "hat ihnen", "zahlung erhalten")):
            store.add_income(db_path, amount, "paypal", subject[:200])
            return f"PayPal-Eingang erfasst: {amount:.2f} €".replace(".", ",")
        if not any(w in low for w in ("gesendet", "zahlung", "gezahlt", "bezahlt", "gekauft")):
            return None  # Login-Hinweis, Werbung o.ä. — nicht anfassen
        payee = None
        pm = _PAYPAL_AN_RE.search(text) or _PAYPAL_AN_FALLBACK_RE.search(subject)
        if pm:
            payee = pm.group(1).strip().strip('"„“')[:100] or None
        expense_id = store.add_expense(
            db_path, amount, "EUR", payee, "paypal", subject[:200])
        logger.info("PayPal-Ausgabe #%s erfasst: %.2f EUR an %s", expense_id, amount, payee)
        return (f"PayPal-Zahlung erfasst: {amount:.2f} € "
                f"an {payee or 'unbekannt'}").replace(".", ",", 1)

    if "sparkasse" in sender or "kontowecker" in sender or "kontowecker" in low:
        # Nur EINGÄNGE erfassen — Kartenzahlungen kommen schon über Apple Pay,
        # sonst würden Ausgaben doppelt gezählt.
        if any(w in low for w in ("gutschrift", "geldeingang", "überweisungseingang",
                                  "eingegangen", "gutgeschrieben")):
            store.add_income(db_path, amount, "sparkasse", subject[:200])
            return f"Geldeingang auf der Sparkasse: {amount:.2f} €".replace(".", ",")
        return None

    return None


def _extract_termin(config: Config, mail: dict) -> dict | None:
    """Fragt das LLM, ob die Mail einen konkreten Termin enthält."""
    now = datetime.now(ZoneInfo(config.timezone))
    user = (
        f"Heute ist {now.strftime('%A, %d.%m.%Y %H:%M')} (Zeitzone {config.timezone}).\n\n"
        f"Von: {mail['from']}\nBetreff: {mail['subject']}\nDatum: {mail['date']}\n"
        f"Inhalt (Auszug):\n{mail['snippet']}"
    )
    raw = llm.run_tool_loop(
        config, config.orchestrator_model, _SYSTEM, [{"role": "user", "content": user}]
    )
    try:
        cleaned = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
        result = json.loads(cleaned)
    except json.JSONDecodeError:
        logger.warning("E-Mail-Wächter: LLM-Antwort war kein JSON: %.120s", raw)
        return None
    if not (result.get("hat_termin") and result.get("titel") and result.get("start_iso")):
        return None
    return result


def check(config: Config) -> list[str]:
    """Neue ungelesene Mails prüfen. Rückgabe: Benachrichtigungstexte für den Nutzer.

    Beim allerersten Lauf werden vorhandene Mails nur als gesehen markiert
    (Baseline), damit nicht der ganze alte Posteingang verarbeitet wird.
    """
    state_exists = _state_path(config).exists()
    s = runtime_settings.load(config)
    seen = _load_seen(config)
    seen_set = set(seen)
    notes: list[str] = []

    for account, result in email_imap.fetch_all(config, limit=10, snippet_len=600).items():
        if not result.get("ok"):
            continue
        for mail in result["mails"]:
            key = _mail_key(account, mail)
            if key in seen_set:
                continue
            seen.append(key)
            seen_set.add(key)
            if not state_exists:
                continue  # Baseline-Lauf: nichts verarbeiten

            # Paket-Radar zuerst: Versandmails kommen meist von Absendern, die
            # unten als still oder Werbung gelten, sollen aber gemeldet werden.
            if s.get("wf_parcels", True):
                paket = parcels.extract(config.db_path, mail)
                if paket:
                    notes.append(paket)
                    # Versandmails können auch einen Betrag enthalten (z.B. über
                    # PayPal), der soll nicht verloren gehen.
                    extract_finance(config.db_path, mail)
                    continue

            # Luma-Bestätigung: Anmeldung erfolgt, also sofort abgleichen statt
            # bis zum nächsten Takt zu warten. Datum kommt aus dem Feed, nicht
            # aus dem Mailtext.
            if s.get("luma_sync_enabled", True) and luma.is_confirmation(mail):
                from core import eventsync

                result = eventsync.sync(config, s)
                note = eventsync.message(result)
                notes.append(note or "Luma-Anmeldung bestätigt, der Termin steht schon im Kalender.")
                continue

            sender_raw = (mail.get("from") or "").lower()
            if any(q in sender_raw for q in IGNORE_SENDERS):
                continue  # reine Werbung — komplett ignorieren

            # Stille Absender: Zahlungs- und Kontomails werden
            # gelesen und verbucht (Ausgaben/Eingänge), aber es gibt KEINE
            # WhatsApp-Benachrichtigung — die Mails spammen sonst zu.
            sender = (mail.get("from") or "").lower()
            if any(q in sender for q in QUIET_SENDERS):
                fin_note = extract_finance(config.db_path, mail)
                if fin_note:
                    logger.info("Finanz-Mail still verbucht: %s", fin_note)
                continue

            # Finanz-Mails anderer Absender (z.B. Kontowecker-Weiterleitung)
            fin_note = extract_finance(config.db_path, mail)
            if fin_note:
                logger.info("Finanz-Mail still verbucht: %s", fin_note)
                continue

            termin = _extract_termin(config, mail)
            if termin is None:
                continue
            try:
                cal_msg = calendar_caldav.create_event(
                    config,
                    termin["titel"],
                    termin["start_iso"],
                    termin.get("end_iso") or None,
                    termin.get("ort") or None,
                )
            except Exception as e:
                logger.exception("E-Mail-Wächter: Termin konnte nicht angelegt werden")
                cal_msg = f"Konnte den Termin nicht eintragen ({e}), bitte manuell prüfen."
            notes.append(
                f"Neue Mail von {mail['from']}\n"
                f"„{mail['subject']}“: {termin.get('kurzinfo', '')}\n"
                f"{cal_msg}"
            )

    _save_seen(config, seen)
    return notes

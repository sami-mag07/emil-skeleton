"""Paket-Radar: Sendungsnummern aus Versandmails lesen und Status verfolgen.

Bewusst ohne LLM und ohne Tracking-API: die Versanddienstleister schicken ihre
Statusmails selbst („Ihre Sendung ist unterwegs", „wurde zugestellt"). Emil
erkennt daraus Dienstleister, Sendungsnummer und Status, merkt sich beides und
meldet nur echte Änderungen. Einen Zusteller anonym abzufragen geht ohne
API-Schlüssel nicht zuverlässig, deshalb bekommt der Nutzer stattdessen den fertigen
Verfolgungs-Link mitgeschickt.

Blockierend, über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
import re

from db import store

logger = logging.getLogger(__name__)

# Reihenfolge zählt: der erste Dienstleister mit Treffer gewinnt.
# „hints" matchen auf Absender UND Text, „patterns" auf die Nummer selbst.
CARRIERS: list[dict] = [
    {
        "id": "dhl", "name": "DHL",
        "hints": ("dhl.de", "dhl.com", "@dhl", "dhl paket", "deutsche post"),
        "patterns": [r"\b(\d{12,20})\b", r"\b(JJD\d{15,20})\b", r"\b(JVGL\w{10,20})\b"],
        "url": "https://www.dhl.de/de/privatkunden/pakete-empfangen/verfolgen.html?piececode={}",
    },
    {
        "id": "hermes", "name": "Hermes",
        "hints": ("hermes", "myhermes"),
        "patterns": [r"\b(\d{14})\b", r"\b(H\d{13,19})\b"],
        "url": "https://www.myhermes.de/empfangen/sendungsverfolgung/sendungsinformation/#{}",
    },
    {
        "id": "dpd", "name": "DPD",
        "hints": ("dpd.de", "dpd.com", "@dpd"),
        "patterns": [r"\b(\d{14})\b"],
        "url": "https://tracking.dpd.de/status/de_DE/parcel/{}",
    },
    {
        "id": "gls", "name": "GLS",
        "hints": ("gls-group", "gls-pakete", "@gls"),
        "patterns": [r"\b(\d{11,14})\b"],
        "url": "https://gls-group.com/DE/de/paketverfolgung?match={}",
    },
    {
        "id": "ups", "name": "UPS",
        "hints": ("ups.com", "@ups"),
        "patterns": [r"\b(1Z[0-9A-Z]{16})\b"],
        "url": "https://www.ups.com/track?loc=de_DE&tracknum={}",
    },
    {
        "id": "fedex", "name": "FedEx",
        "hints": ("fedex",),
        "patterns": [r"\b(\d{12})\b", r"\b(\d{15})\b"],
        "url": "https://www.fedex.com/fedextrack/?trknbr={}",
    },
    {
        "id": "amazon", "name": "Amazon",
        "hints": ("amazon.de", "amazon.com", "@amazon"),
        "patterns": [r"\b(TBA\d{10,14})\b", r"\b(\d{3}-\d{7}-\d{7})\b"],
        "url": "https://www.amazon.de/progress-tracker/package/ref=pe_track?trackingId={}",
    },
]

# Reihenfolge zählt: „zugestellt" schlägt „unterwegs", wenn beides vorkommt.
_STATUS_WORDS: list[tuple[str, tuple[str, ...]]] = [
    ("zugestellt", ("zugestellt", "delivered", "wurde geliefert", "erfolgreich abgestellt",
                    "beim nachbarn abgegeben", "an nachbarn")),
    ("abholbereit", ("abholbereit", "liegt zur abholung", "packstation", "paketshop",
                     "filiale abholen", "ready for pickup", "abgabe im shop")),
    ("zustellversuch", ("zustellversuch", "nicht angetroffen", "konnten wir nicht zustellen",
                        "zustellung fehlgeschlagen", "delivery attempt")),
    ("unterwegs", ("unterwegs", "versandt", "verschickt", "versandbestätigung", "on its way",
                   "shipped", "hat unser lager verlassen", "wird zugestellt", "in zustellung",
                   "sendungsverfolgung", "voraussichtliche zustellung", "paket kommt")),
]

STATUS_TEXT = {
    "unterwegs": "ist unterwegs",
    "zustellversuch": "konnte nicht zugestellt werden",
    "abholbereit": "liegt zur Abholung bereit",
    "zugestellt": "ist da",
}

# Ohne diese Wörter fasst Emil eine Mail gar nicht erst an: verhindert, dass
# irgendeine lange Zahl in einer Rechnung als Sendungsnummer durchgeht.
_TRIGGER = ("sendung", "paket", "versand", "lieferung", "zustell", "tracking",
            "shipment", "parcel", "delivery")


def _plain(mail: dict) -> str:
    return " ".join(str(mail.get(k) or "") for k in ("from", "subject", "snippet"))


def detect_status(text: str) -> str:
    low = text.lower()
    for status, words in _STATUS_WORDS:
        if any(w in low for w in words):
            return status
    return "unterwegs"


def detect_carrier(text: str) -> dict | None:
    low = text.lower()
    for carrier in CARRIERS:
        if any(h in low for h in carrier["hints"]):
            return carrier
    return None


def find_tracking(carrier: dict, text: str) -> str | None:
    """Erste Nummer, die zum Muster des Dienstleisters passt."""
    for pattern in carrier["patterns"]:
        match = re.search(pattern, text)
        if match:
            return match.group(1)
    return None


def tracking_url(carrier_id: str, tracking: str) -> str:
    carrier = next((c for c in CARRIERS if c["id"] == carrier_id), None)
    return carrier["url"].format(tracking) if carrier else ""


def carrier_name(carrier_id: str) -> str:
    carrier = next((c for c in CARRIERS if c["id"] == carrier_id), None)
    return carrier["name"] if carrier else carrier_id


def extract(db_path, mail: dict) -> str | None:
    """Versandmail auswerten. Rückgabe: Nachricht für den Nutzer oder None.

    None heißt: keine Sendung erkannt oder der Status ist unverändert. Damit
    meldet Emil dasselbe Paket nicht bei jeder Werbemail des Shops erneut.
    """
    text = _plain(mail)
    low = text.lower()
    if not any(w in low for w in _TRIGGER):
        return None

    carrier = detect_carrier(text)
    if carrier is None:
        return None
    tracking = find_tracking(carrier, text)
    if not tracking:
        return None

    status = detect_status(text)
    merchant = (mail.get("from") or "").split("<")[0].strip().strip('"') or None
    try:
        change = store.upsert_parcel(db_path, tracking, carrier["id"], status, merchant)
    except Exception:
        logger.exception("Paket konnte nicht gespeichert werden")
        return None
    if change is None:
        return None

    kopf = "Neues Paket" if change == "neu" else "Paket-Update"
    return (f"{kopf}: {carrier['name']} {STATUS_TEXT[status]}.\n"
            f"{tracking}\n{carrier['url'].format(tracking)}")

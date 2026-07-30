"""Verbindungen prüfen: klappt die Anbindung wirklich, hier und jetzt?

Das Dashboard zeigt bisher nur, OB Zugangsdaten gesetzt sind. Das reicht nicht:
ein abgelaufenes App-Passwort sieht genauso aus wie ein gutes. Diese Prüfungen
sprechen die Dienste wirklich an und geben eine Antwort in Klartext zurück.

Blockierend, über asyncio.to_thread() aufrufen. Nur lesende Aufrufe, nichts wird
verändert. Alle Fehler werden in eine verständliche Zeile übersetzt.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

import httpx

from core.config import Config
from db import store

logger = logging.getLogger(__name__)

_TIMEOUT = 20.0

TOOLS = ("openai", "email", "icloud", "obsidian", "whatsapp", "luma", "applepay")


def _ok(text: str) -> dict:
    return {"ok": True, "text": text}


def _fail(text: str) -> dict:
    return {"ok": False, "text": text}


def _check_openai(config: Config) -> dict:
    if not config.openai_api_key:
        return _fail("Kein Schlüssel hinterlegt (OPENAI_API_KEY in der .env).")
    try:
        r = httpx.get("https://api.openai.com/v1/models",
                      headers={"Authorization": f"Bearer {config.openai_api_key}"},
                      timeout=_TIMEOUT)
    except Exception as e:
        return _fail(f"Keine Verbindung: {e}")
    if r.status_code == 401:
        return _fail("Der Schlüssel wird abgelehnt. Neuen anlegen und in die .env eintragen.")
    if r.status_code != 200:
        return _fail(f"Antwort {r.status_code} von OpenAI.")
    return _ok(f"Verbunden. Emil denkt mit {config.orchestrator_model}.")


def _check_email(config: Config) -> dict:
    from integrations import email_imap

    konten = {"Gmail": (config.gmail_address, "gmail"),
              "web.de": (config.webde_address, "webde")}
    aktiv = {name: key for name, (adresse, key) in konten.items() if adresse}
    if not aktiv:
        return _fail("Noch kein Postfach hinterlegt.")

    zeilen, alle_ok = [], True
    for name, key in aktiv.items():
        result = email_imap.fetch_account(config, key, limit=1, unseen_only=False)
        if result.get("ok"):
            zeilen.append(f"{name}: verbunden")
        else:
            alle_ok = False
            # Der Konto-Name steht schon vorne, das Präfix aus der Fehlermeldung raus
            grund = str(result.get("error", "Login fehlgeschlagen"))
            zeilen.append(f"{name}: {grund.split(': ', 1)[-1]}")
    return {"ok": alle_ok, "text": ", ".join(zeilen)}


def _check_icloud(config: Config) -> dict:
    from integrations import calendar_caldav

    if not config.caldav_app_password:
        return _fail("Kein App-Passwort hinterlegt (CALDAV_APP_PASSWORD).")
    try:
        events = calendar_caldav.list_events(config, days=7)
    except Exception as e:
        return _fail(f"Kalender nicht erreichbar: {e}")
    return _ok(f"Verbunden. {len(events)} Termine in den nächsten 7 Tagen.")


def _check_obsidian(config: Config) -> dict:
    vault = config.obsidian_vault_path
    if not vault:
        return _fail("Kein Pfad hinterlegt (OBSIDIAN_VAULT_PATH).")
    pfad = Path(vault)
    if not pfad.exists():
        return _fail(f"Ordner nicht gefunden: {pfad}")
    notizen = sum(1 for _ in pfad.rglob("*.md"))
    return _ok(f"Verbunden. {notizen} Notizen im Vault.")


def _check_whatsapp(config: Config) -> dict:
    if not (config.openwa_base_url and config.openwa_api_key):
        return _fail("Gateway nicht hinterlegt (OPENWA_BASE_URL, OPENWA_API_KEY).")
    try:
        r = httpx.get(f"{config.openwa_base_url}/sessions",
                      headers={"X-Api-Key": config.openwa_api_key}, timeout=_TIMEOUT)
        r.raise_for_status()
        sessions = r.json()
    except Exception as e:
        return _fail(f"Gateway antwortet nicht: {e}")

    for s in sessions if isinstance(sessions, list) else []:
        if s.get("name") == config.whatsapp_session or s.get("id") == config.whatsapp_session:
            status = str(s.get("status", "?")).lower()
            if status in ("ready", "connected", "working"):
                return _ok(f"Verbunden als {s.get('phone') or 'unbekannte Nummer'}.")
            return _fail(f"Sitzung ist {status}. Im Gateway neu starten.")
    return _fail(f"Sitzung „{config.whatsapp_session}“ gibt es im Gateway nicht.")


def _check_luma(config: Config) -> dict:
    from core import settings as runtime_settings
    from integrations import luma

    s = runtime_settings.load(config)
    url = (s.get("luma_ical_url") or "").strip()
    if not url:
        return _fail("Keine Abo-URL hinterlegt.")
    events = luma.fetch_registrations(url, config.timezone)
    if not events:
        return _fail("Feed antwortet nicht oder ist leer.")
    anmeldung = "Anmelden ist möglich." if config.luma_session_cookie \
        else "Zum Anmelden fehlt noch das Cookie in der .env."
    return _ok(f"Verbunden. {len(events)} Events im Feed. {anmeldung}")


def _check_applepay(config: Config) -> dict:
    if not os.getenv("EXPENSE_HOOK_SECRET", "").strip():
        return _fail("Kein Schlüssel gesetzt (EXPENSE_HOOK_SECRET in der .env).")
    try:
        ausgaben = [e for e in store.list_expenses(config.db_path, days=90)
                    if (e.get("source") or "") == "apple-pay"]
    except Exception:
        logger.exception("Apple-Pay-Prüfung fehlgeschlagen")
        ausgaben = []
    if not ausgaben:
        return _fail("Schlüssel steht bereit, es kam aber noch keine Buchung an. "
                     "Kurzbefehl auf dem iPhone anlegen.")
    return _ok(f"Läuft. {len(ausgaben)} Buchungen in den letzten 90 Tagen.")


_CHECKS = {
    "openai": _check_openai,
    "email": _check_email,
    "icloud": _check_icloud,
    "obsidian": _check_obsidian,
    "whatsapp": _check_whatsapp,
    "luma": _check_luma,
    "applepay": _check_applepay,
}


def check(config: Config, tool: str) -> dict:
    """Eine Anbindung prüfen. Unbekannte Werkzeuge geben eine klare Absage."""
    fn = _CHECKS.get(tool)
    if fn is None:
        return _fail("Für diese Anbindung gibt es noch keine Prüfung.")
    try:
        return fn(config)
    except Exception as e:
        logger.exception("Prüfung %s fehlgeschlagen", tool)
        return _fail(f"Prüfung fehlgeschlagen: {e}")

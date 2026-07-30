"""E-Mails per IMAP lesen (nur lesen, nie senden/löschen).

Unterstützt Gmail und Web.de; Konten ohne Zugangsdaten werden übersprungen.
Blockierend – im Bot über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import email
import email.header
import imaplib
import logging
import re

from core.config import Config

logger = logging.getLogger(__name__)

_HOSTS = {"gmail": "imap.gmail.com", "webde": "imap.web.de"}


def _decode(value: str | None) -> str:
    if not value:
        return ""
    parts = email.header.decode_header(value)
    out = []
    for text, enc in parts:
        if isinstance(text, bytes):
            out.append(text.decode(enc or "utf-8", errors="replace"))
        else:
            out.append(text)
    return " ".join(out).strip()


def _snippet(msg: email.message.Message, max_len: int = 200) -> str:
    """Erster Text-Teil der Mail, auf Snippet-Länge gekürzt."""
    part = msg
    if msg.is_multipart():
        part = next((p for p in msg.walk() if p.get_content_type() == "text/plain"), None)
        if part is None:
            return ""
    try:
        payload = part.get_payload(decode=True)
        if payload is None:
            return ""
        charset = part.get_content_charset() or "utf-8"
        text = payload.decode(charset, errors="replace")
    except Exception:
        return ""
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len]


def _is_bulk(msg: email.message.Message) -> bool:
    """Massenmail (Newsletter, Werbung, Benachrichtigung)?

    Verlässlicher als Absender-Listen: echte Newsletter müssen einen
    Abmelde-Header mitschicken, persönliche Mails haben ihn nie.
    """
    if msg.get("List-Unsubscribe") or msg.get("List-Id"):
        return True
    return (msg.get("Precedence") or "").strip().lower() in ("bulk", "list", "junk")


def _fetch(
    host: str, address: str, password: str, limit: int, unseen_only: bool,
    snippet_len: int = 200,
) -> list[dict]:
    with imaplib.IMAP4_SSL(host) as imap:
        imap.login(address, password)
        imap.select("INBOX", readonly=True)  # readonly: nichts wird als gelesen markiert
        criteria = "UNSEEN" if unseen_only else "ALL"
        _, data = imap.search(None, criteria)
        ids = data[0].split()
        mails = []
        for mail_id in reversed(ids[-limit:]):
            _, msg_data = imap.fetch(mail_id, "(RFC822)")
            msg = email.message_from_bytes(msg_data[0][1])
            mails.append(
                {
                    "id": _decode(msg.get("Message-ID")),
                    "from": _decode(msg.get("From")),
                    "subject": _decode(msg.get("Subject")) or "(kein Betreff)",
                    "date": _decode(msg.get("Date")),
                    "snippet": _snippet(msg, snippet_len),
                    "bulk": _is_bulk(msg),
                }
            )
        return mails


def fetch_account(
    config: Config, account: str, limit: int = 5, unseen_only: bool = True,
    snippet_len: int = 200,
) -> dict:
    """Liest ein Konto ('gmail' | 'webde'). Gibt {'ok', 'mails' | 'error'} zurück."""
    creds = {
        "gmail": (config.gmail_address, config.gmail_app_password),
        "webde": (config.webde_address, config.webde_app_password),
    }.get(account)
    if creds is None:
        return {"ok": False, "error": f"Unbekanntes Konto: {account}"}
    address, password = creds
    if not (address and password):
        return {"ok": False, "error": f"{account}: keine Zugangsdaten in der .env"}
    try:
        mails = _fetch(_HOSTS[account], address, password, limit, unseen_only, snippet_len)
        return {"ok": True, "mails": mails}
    except imaplib.IMAP4.error as e:
        logger.warning("IMAP-Login %s fehlgeschlagen: %s", account, e)
        return {"ok": False, "error": f"{account}: Login fehlgeschlagen, App-Passwort prüfen"}
    except Exception as e:
        logger.exception("IMAP %s Fehler", account)
        return {"ok": False, "error": f"{account}: {e}"}


def fetch_all(
    config: Config, limit: int = 5, unseen_only: bool = True, snippet_len: int = 200,
) -> dict[str, dict]:
    """Alle konfigurierten Konten lesen."""
    return {
        acct: fetch_account(config, acct, limit, unseen_only, snippet_len)
        for acct in ("gmail", "webde")
    }

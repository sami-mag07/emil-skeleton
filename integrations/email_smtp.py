"""E-Mails per SMTP im Namen des Nutzers senden (zwei Konten).

Blockierend – im Bot über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
import smtplib
from email.message import EmailMessage
from email.utils import formataddr

from core.config import Config

logger = logging.getLogger(__name__)

# (Host, Port, Modus) – Web.de braucht STARTTLS, Gmail geht direkt über SSL
_HOSTS = {
    "gmail": ("smtp.gmail.com", 465, "ssl"),
    "webde": ("smtp.web.de", 587, "starttls"),
}


def send_email(config: Config, account: str, to: str, subject: str, body: str) -> str:
    """Eine fertig formulierte Text-Mail senden. Gibt eine Statusmeldung zurück."""
    creds = {
        "gmail": (config.gmail_address, config.gmail_app_password),
        "webde": (config.webde_address, config.webde_app_password),
    }.get(account)
    if creds is None:
        return f"Fehler: unbekanntes Konto '{account}' (gmail oder webde)."
    address, password = creds
    if not (address and password):
        return f"Fehler: {account} hat keine Zugangsdaten in der .env."
    if not to.strip():
        return "Fehler: keine Empfänger-Adresse angegeben."

    msg = EmailMessage()
    # Anzeigename des Absenders kommt aus der .env (EMAIL_SENDER_NAME/OWNER_NAME);
    # ohne Eintrag verschickt der Client die Mail nur unter der Adresse.
    msg["From"] = formataddr(
        (config.email_sender_name or config.owner_name, address)
    )
    msg["To"] = to
    msg["Subject"] = subject
    msg.set_content(body)

    host, port, mode = _HOSTS[account]
    try:
        if mode == "ssl":
            with smtplib.SMTP_SSL(host, port, timeout=30) as smtp:
                smtp.login(address, password)
                smtp.send_message(msg)
        else:
            with smtplib.SMTP(host, port, timeout=30) as smtp:
                smtp.starttls()
                smtp.login(address, password)
                smtp.send_message(msg)
    except smtplib.SMTPAuthenticationError:
        return (f"Fehler: {account}-Login abgelehnt, App-Passwort prüfen "
                "(SMTP muss im Konto aktiviert sein).")
    except Exception as e:
        logger.exception("SMTP %s Fehler", account)
        return f"Fehler beim Senden über {account}: {e}"

    logger.info("Mail über %s an %s gesendet: %s", account, to, subject)
    return f"Mail über {account} an {to} gesendet: „{subject}“"

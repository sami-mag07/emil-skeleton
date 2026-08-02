"""WhatsApp-Kanal über ein OpenWA-Gateway (separater Dienst, nicht Teil dieses Repos).

Der Agent wird nicht dupliziert: das Gateway liefert eingehende WhatsApp-Nachrichten
per Webhook an diesen Adapter, der sie an denselben Orchestrator gibt wie der
Telegram-Bot und die Antwort über die REST-API des Gateways zurückschickt.

Erwartet werden die Endpunkte GET /sessions, GET|POST|DELETE
/sessions/<id>/webhooks und POST /sessions/<id>/send-text, Auth per Bearer-Token.
Ohne Gateway bleibt Telegram der einzige Kanal, die Logik dahinter ist dieselbe.

Feste Sicherheitsregeln (nicht optional):
- Whitelist: es reagiert AUSSCHLIESSLICH auf die eine freigegebene Nummer, alles andere
  wird still ignoriert (ohne WHATSAPP_ALLOWED_NUMBER startet der Kanal nicht)
- Gesendet wird NUR an diese Nummer: Antworten auf seine Nachrichten und
  proaktive Hinweise (Erinnerungen, Briefing, E-Mail-Termine). Nie an fremde
  Nummern, keine Broadcasts.
- Menschliches Tempo: kleine zufällige Verzögerung vor jeder Antwort
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import logging
import random
import tempfile
from collections import OrderedDict
from pathlib import Path

import aiohttp
from aiohttp import web

from core import speech, tts
from core.config import Config
from db import message_log

logger = logging.getLogger(__name__)

REPLY_DELAY_SECONDS = (1.5, 4.5)  # menschliches Tempo: Pause vor jeder Antwort
MAX_TEXT_LENGTH = 4096  # OpenWA-Limit für send-text
WEBHOOK_PATH = "/openwa/webhook"


def _log(config: Config, direction: str, kind: str, content: str) -> None:
    """Nachricht ins Dashboard-Log schreiben – Fehler dürfen den Kanal nie stören."""
    try:
        message_log.log_message(config.db_path, "whatsapp", direction, kind, content)
    except Exception:
        logger.exception("Message-Log fehlgeschlagen")


# ---------------------------------------------------------------- Whitelist

def _digits(number: str) -> str:
    return "".join(ch for ch in number if ch.isdigit())


def is_allowed(sender: str | None, allowed_number: str) -> bool:
    """Nur die freigegebene Nummer darf den Agenten benutzen.

    `sender` kommt als WhatsApp-ID (z.B. "49171234567@c.us") oder nackte
    Nummer; verglichen wird nur die Ziffernfolge, damit +49/0049/Leerzeichen
    keine Rolle spielen.
    """
    if not sender or not allowed_number:
        return False
    sender_digits = _digits(sender.split("@")[0])
    return bool(sender_digits) and sender_digits == _digits(allowed_number)


# ------------------------------------------------------------ OpenWA-Client

class OpenWAClient:
    """Dünner Client für die OpenWA-REST-API (Senden + Webhook-Registrierung)."""

    def __init__(self, config: Config) -> None:
        self._base = config.openwa_base_url
        self._headers = {"Authorization": f"Bearer {config.openwa_api_key}"}
        self._session_name = config.whatsapp_session
        self.session_id: str | None = None
        self._http: aiohttp.ClientSession | None = None

    async def start(self) -> None:
        self._http = aiohttp.ClientSession(
            headers=self._headers, timeout=aiohttp.ClientTimeout(total=60)
        )
        await self._resolve_session()

    async def close(self) -> None:
        if self._http is not None:
            await self._http.close()

    async def _resolve_session(self) -> None:
        """Session-Name (z.B. "orchestrator") in die Session-ID auflösen."""
        async with self._http.get(f"{self._base}/sessions") as resp:
            resp.raise_for_status()
            sessions = await resp.json()
        for s in sessions:
            if s.get("name") == self._session_name or s.get("id") == self._session_name:
                self.session_id = s["id"]
                logger.info(
                    "OpenWA-Session gefunden: %s (%s, Status %s)",
                    s.get("name"), s.get("phone"), s.get("status"),
                )
                return
        raise RuntimeError(
            f"OpenWA-Session '{self._session_name}' nicht gefunden – "
            "Name im Dashboard (http://localhost:2886) prüfen."
        )

    async def ensure_webhook(self, url: str, secret: str) -> None:
        """Webhook für message.received registrieren, falls noch nicht vorhanden."""
        base = f"{self._base}/sessions/{self.session_id}/webhooks"
        async with self._http.get(base) as resp:
            resp.raise_for_status()
            hooks = await resp.json()
        for h in hooks:
            if h.get("url") == url:
                return
            # Veraltete Registrierung auf anderen Host (z.B. nach Server-Umzug) entfernen,
            # sonst versucht das Gateway weiter, die alte URL zu erreichen
            if h.get("url", "").endswith(WEBHOOK_PATH):
                async with self._http.delete(f"{base}/{h['id']}") as resp:
                    resp.raise_for_status()
                logger.info("Veralteten OpenWA-Webhook entfernt: %s", h.get("url"))
        payload: dict = {"url": url, "events": ["message.received"]}
        if secret:
            payload["secret"] = secret
        async with self._http.post(base, json=payload) as resp:
            resp.raise_for_status()
        logger.info("OpenWA-Webhook registriert: %s", url)

    async def send_text(self, chat_id: str, text: str) -> None:
        url = f"{self._base}/sessions/{self.session_id}/messages/send-text"
        for i in range(0, len(text), MAX_TEXT_LENGTH):
            chunk = text[i : i + MAX_TEXT_LENGTH]
            async with self._http.post(url, json={"chatId": chat_id, "text": chunk}) as resp:
                resp.raise_for_status()

    async def send_audio_mp3(self, chat_id: str, mp3_path: Path) -> None:
        """MP3 als Audio-Nachricht senden (ohne ffmpeg kein OGG/Opus-Voice-PTT)."""
        url = f"{self._base}/sessions/{self.session_id}/messages/send-audio"
        payload = {
            "chatId": chat_id,
            "base64": base64.b64encode(mp3_path.read_bytes()).decode(),
            "mimetype": "audio/mpeg",
            "filename": "antwort.mp3",
        }
        async with self._http.post(url, json=payload) as resp:
            resp.raise_for_status()

    async def resolve_phone(self, contact_id: str) -> str | None:
        """@lid-Absender best-effort in eine Telefonnummer auflösen."""
        url = f"{self._base}/sessions/{self.session_id}/contacts/{contact_id}/phone"
        try:
            async with self._http.get(url) as resp:
                if resp.status != 200:
                    return None
                data = await resp.json()
                return data.get("phone")
        except Exception:
            logger.exception("OpenWA: LID-Auflösung fehlgeschlagen (%s)", contact_id)
            return None

    async def fetch_media(
        self, chat_id: str, message_id: str
    ) -> tuple[bytes, str, str] | None:
        """Medien einer Nachricht über die Chat-History nachladen (Fallback).

        Achtung: Die Baileys-Engine implementiert getChatHistory nicht (501) –
        dort MUSS das Inline-Media aus dem Webhook-Payload genutzt werden
        (siehe inline_media()). Dieser Pfad bleibt für whatsapp-web.js-Sessions.
        """
        url = (
            f"{self._base}/sessions/{self.session_id}/messages/{chat_id}/history"
            "?includeMedia=true&limit=25"
        )
        async with self._http.get(url) as resp:
            resp.raise_for_status()
            messages = await resp.json()
        for m in messages:
            if m.get("id") != message_id:
                continue
            media = m.get("media") or {}
            data = media.get("data")
            if not data:
                return None
            return (
                base64.b64decode(data),
                media.get("mimetype") or "application/octet-stream",
                media.get("filename") or "datei",
            )
        return None


def inline_media(data: dict) -> tuple[bytes, str, str] | None:
    """Media direkt aus dem Webhook-Payload holen -> (bytes, mimetype, filename).

    Das Gateway hängt eingehende Medien als Base64 an die message.received-
    Payload (data.media.data); bei Überschreitung des Größen-Caps ist nur der
    Umschlag da (omitted=true) -> None, dann greift der History-Fallback.
    """
    media = data.get("media")
    if not isinstance(media, dict) or not media.get("data"):
        return None
    try:
        blob = base64.b64decode(media["data"])
    except (ValueError, TypeError):
        logger.warning("WhatsApp: Inline-Media nicht dekodierbar")
        return None
    return (
        blob,
        media.get("mimetype") or "application/octet-stream",
        media.get("filename") or "datei",
    )


# ------------------------------------------------------------------ Handler

async def _respond(text: str, config: Config) -> str:
    """Nachricht durch den Orchestrator verarbeiten (blockierend -> Thread)."""
    from agents import orchestrator

    try:
        return await asyncio.to_thread(orchestrator.handle, text, config)
    except Exception:
        logger.exception("Orchestrator fehlgeschlagen")
        return "⚠️ Da ist bei der Verarbeitung etwas schiefgelaufen. Versuch es bitte nochmal."


async def _deliver(config: Config, client: OpenWAClient, chat_id: str, reply: str) -> None:
    """Antwort zustellen: normalerweise als Text; hat der Orchestrator [[AUDIO]]
    gesetzt (der Nutzer hat ausdrücklich eine Sprachantwort verlangt), als Audio."""
    wants_audio, text = tts.split_audio_marker(reply)
    if wants_audio:
        spoken = tts.plain_for_speech(text)
        if spoken:
            try:
                with tempfile.TemporaryDirectory(prefix="wa-tts-") as tmp:
                    mp3_path = Path(tmp) / "reply.mp3"
                    await tts.synthesize(spoken, mp3_path, config.tts_voice, config=config)
                    await client.send_audio_mp3(chat_id, mp3_path)
                _log(config, "out", "voice", spoken)
                return
            except Exception:
                logger.exception("Audio-Antwort fehlgeschlagen – sende stattdessen Text")
    await client.send_text(chat_id, text)
    _log(config, "out", "text", text)


async def _process(app: web.Application, payload: dict) -> None:
    config: Config = app["config"]
    client: OpenWAClient = app["client"]
    data = payload.get("data") or {}

    # Reply-only: eigene Nachrichten und Gruppen niemals beantworten
    if data.get("fromMe") or data.get("isGroup"):
        return

    # Whitelist – erste Prüfung, alles andere wird still ignoriert
    sender = data.get("senderPhone") or data.get("from") or ""
    allowed = is_allowed(sender, config.whatsapp_allowed_number)
    if not allowed and sender.endswith("@lid"):
        # WhatsApp versteckt Nummern oft hinter @lid-IDs -> über OpenWA auflösen (gecacht)
        cache: dict = app["lid_cache"]
        phone = cache.get(sender)
        if phone is None:
            phone = await client.resolve_phone(sender) or ""
            cache[sender] = phone
        allowed = is_allowed(phone, config.whatsapp_allowed_number)
    if not allowed:
        logger.warning("WhatsApp: Nachricht von nicht erlaubtem Absender ignoriert: %s", sender)
        return

    chat_id = data.get("chatId") or data.get("from")
    message_id = data.get("id") or ""
    kind = data.get("type") or "text"
    body = (data.get("body") or "").strip()

    # Menschliches Tempo: Zweitnummer unauffällig halten
    await asyncio.sleep(random.uniform(*REPLY_DELAY_SECONDS))

    try:
        if kind in ("voice", "audio", "ptt"):
            await _handle_voice(app, config, client, chat_id, message_id, inline_media(data))
        elif kind in ("image", "document"):
            await _handle_attachment(app, config, client, chat_id, message_id, body,
                                     inline_media(data))
        elif kind == "contact":
            await _handle_shared_contact(app, config, client, chat_id, body)
        elif kind == "reaction":
            # Daumen hoch auf die Event-Rückfrage = "Ja, eintragen"
            emoji = (data.get("body") or data.get("reaction") or data.get("emoji") or "").strip()
            if emoji:
                reply = await _finish_pending_signup(app, config, chat_id, emoji)
                if reply is None:
                    reply = await _finish_pending_event(app, config, chat_id, emoji)
                if reply is not None:
                    await _deliver(config, client, chat_id, reply)
        elif body:
            _log(config, "in", "text", body)
            # Wartet ein frisch erkannter Kontakt auf Kontext? Dann ist diese
            # Nachricht der Kontext ("kennengelernt auf X ...").
            reply = await _finish_pending_contact(app, config, chat_id, body)
            if reply is None:
                reply = await _finish_pending_signup(app, config, chat_id, body)
            if reply is None:
                reply = await _finish_pending_event(app, config, chat_id, body)
            if reply is None:
                reply = await _respond(body, config)
            await _deliver(config, client, chat_id, reply)
    except Exception:
        logger.exception("WhatsApp: Verarbeitung fehlgeschlagen (type=%s)", kind)
        try:
            await client.send_text(
                chat_id, "⚠️ Da ist etwas schiefgelaufen. Versuch es bitte nochmal."
            )
        except Exception:
            logger.exception("WhatsApp: Konnte Fehlermeldung nicht senden")


async def _finish_pending_signup(
    app: web.Application, config: Config, chat_id: str, body: str
) -> str | None:
    """Antwort auf einen Event-Vorschlag? -> anmelden und Kalender nachziehen."""
    from core import signup

    pending: dict = app.setdefault("pending_signups", {})
    offer = pending.get(chat_id)
    if not signup.is_fresh(offer):
        pending.pop(chat_id, None)
        return None

    events = offer["events"]
    choice = signup.parse_choice(body, len(events))
    if choice is None:
        return None                      # Nachricht gehört nicht zur Frage
    pending.pop(chat_id, None)
    if not choice:
        return "Alles klar, dann lasse ich das."

    antworten = [await asyncio.to_thread(signup.register_and_sync, config, events[i])
                 for i in choice]
    return "\n\n".join(antworten)


async def _finish_pending_contact(
    app: web.Application, config: Config, chat_id: str, context: str
) -> str | None:
    """Kontext-Nachricht zu einem wartenden LinkedIn-Kontakt? -> Notiz schreiben."""
    from core import contacts

    pending: dict = app.setdefault("pending_contacts", {})
    contact = pending.get(chat_id)
    if not contacts.is_fresh(contact):
        pending.pop(chat_id, None)
        return None
    pending.pop(chat_id, None)
    _cancel_contact_flush(app, chat_id)
    combined = "\n".join(
        part for part in (contact.get("context0", ""), context) if part.strip()
    )
    return await asyncio.to_thread(contacts.save_contact, config, contact, combined)


async def _finish_pending_event(
    app: web.Application, config: Config, chat_id: str, body: str
) -> str | None:
    """Antwort auf eine wartende Event-Rückfrage? -> eintragen/verwerfen/ergänzen.

    Gibt None zurück, wenn die Nachricht nichts mit dem Event zu tun hat —
    dann läuft sie normal weiter und das Event bleibt bis zur TTL vorgemerkt.
    """
    from core import events

    pending: dict = app.setdefault("pending_events", {})
    event = pending.get(chat_id)
    if event is None:
        return None
    if not events.is_fresh(event):
        pending.pop(chat_id, None)
        return None

    verdict = events.parse_confirmation(body)
    if verdict == "no":
        pending.pop(chat_id, None)
        return "Alles klar, ich trage nichts ein."
    corrected = events.apply_correction(event, body)
    if (verdict == "yes" or corrected) and event.get("date"):
        pending.pop(chat_id, None)
        return await asyncio.to_thread(events.save_event, config, event)
    if verdict == "yes" or corrected:
        return ("Mir fehlt noch das Datum. Sag mir kurz, wann das Event ist, "
                "z.B. 28.07. um 19 Uhr.")
    return None


async def _stage_event(
    app: web.Application, config: Config, chat_id: str, event: dict, caption: str
) -> str:
    """Event vormerken; bei direktem Auftrag in der Caption sofort eintragen."""
    from core import events

    if event.get("date") and events.wants_direct_entry(caption):
        return await asyncio.to_thread(events.save_event, config, event)
    app.setdefault("pending_events", {})[chat_id] = event
    if event.get("date"):
        return (f"Event erkannt: {events.summary_line(event)}\n"
                "Soll ich das so in deinen Kalender eintragen? (Ja / Nein)")
    return (f"Event erkannt: {events.summary_line(event)}\n"
            "Ich konnte kein Datum lesen. Sag mir kurz, wann es ist "
            "(z.B. 28.07. um 19 Uhr), dann trage ich es ein.")


_CONTACT_QUESTIONS = (
    "Erzähl mir kurz was zu der Person (Voice oder Text): "
    "Wo habt ihr euch kennengelernt? Was habt ihr besprochen? "
    "Was macht sie beruflich, und was ist der nächste Schritt? "
    "Ich lege sie dann in dein Netzwerk — kommt nichts, "
    "lege ich sie in 15 Minuten so ab.")


async def _stage_contact(
    app: web.Application, config: Config, client: OpenWAClient,
    chat_id: str, contact: dict,
) -> str:
    """Kontakt vormerken, TTL-Flush planen, Rückfrage-Text bauen."""
    from core import contacts

    pending = app.setdefault("pending_contacts", {})
    old = pending.get(chat_id)
    if contacts.is_fresh(old):
        # Vorheriger Kontakt wartet noch auf Kontext -> mit dem ablegen, was da ist
        await asyncio.to_thread(contacts.save_contact, config, old, old.get("context0", ""))
    pending[chat_id] = contact
    _schedule_contact_flush(app, config, client, chat_id, contact)
    return f"👤 Erkannt: {contacts.summary_line(contact)}\n{_CONTACT_QUESTIONS}"


def _cancel_contact_flush(app: web.Application, chat_id: str) -> None:
    task = app.setdefault("contact_flush_tasks", {}).pop(chat_id, None)
    if task is not None:
        task.cancel()


def _schedule_contact_flush(
    app: web.Application, config: Config, client: OpenWAClient,
    chat_id: str, contact: dict,
) -> None:
    """Nach Ablauf der TTL den Kontakt auch ohne Antwort ablegen — nichts verlieren."""
    _cancel_contact_flush(app, chat_id)
    app["contact_flush_tasks"][chat_id] = asyncio.create_task(
        _flush_contact_later(app, config, client, chat_id, contact)
    )


async def _flush_contact_later(
    app: web.Application, config: Config, client: OpenWAClient,
    chat_id: str, contact: dict,
) -> None:
    from core import contacts

    await asyncio.sleep(contacts.PENDING_TTL_SECONDS)
    pending: dict = app.setdefault("pending_contacts", {})
    if pending.get(chat_id) is not contact:
        return
    pending.pop(chat_id, None)
    app.setdefault("contact_flush_tasks", {}).pop(chat_id, None)
    try:
        reply = await asyncio.to_thread(
            contacts.save_contact, config, contact, contact.get("context0", "")
        )
        await client.send_text(chat_id, reply)
        _log(config, "out", "text", reply)
    except Exception:
        logger.exception("WhatsApp: Kontakt-Ablage nach TTL fehlgeschlagen")


async def _handle_shared_contact(
    app: web.Application, config: Config, client: OpenWAClient,
    chat_id: str, vcard_text: str,
) -> None:
    """Geteilter WhatsApp-Kontakt (vCard) -> gleicher Frage-Flow wie LinkedIn-Screenshots,
    Ablage immer unter Netzwerk/."""
    from core import contacts

    _log(config, "in", "contact", vcard_text[:500])
    contact = contacts.parse_vcard(vcard_text)
    if contact is None:
        reply = "🤔 Den geteilten Kontakt konnte ich nicht lesen — schick ihn bitte nochmal."
    else:
        reply = await _stage_contact(app, config, client, chat_id, contact)
    await client.send_text(chat_id, reply)
    _log(config, "out", "text", reply)


async def _handle_voice(
    app: web.Application, config: Config, client: OpenWAClient, chat_id: str,
    message_id: str, media: tuple[bytes, str, str] | None = None,
) -> None:
    if media is None:
        media = await client.fetch_media(chat_id, message_id)
    if media is None:
        await client.send_text(chat_id, "🤔 Ich konnte die Sprachnachricht nicht laden.")
        return
    data, _mime, _name = media

    with tempfile.TemporaryDirectory(prefix="wa-agent-") as tmp:
        tmp_dir = Path(tmp)
        audio_path = tmp_dir / "voice.oga"
        audio_path.write_bytes(data)

        transcript = await asyncio.to_thread(
            speech.transcribe, audio_path, config.whisper_model, config.whisper_language
        )
        if not transcript:
            await client.send_text(chat_id, "🤔 Ich konnte in der Sprachnachricht nichts verstehen.")
            return
        _log(config, "in", "voice", transcript)

        reply = await _finish_pending_contact(app, config, chat_id, transcript)
        if reply is None:
            reply = await _respond(transcript, config)
        # Kein Transkript-Echo, keine automatische Audio-Antwort: der Nutzer will
        # unterwegs kurze Texte; Audio kommt nur bei [[AUDIO]] (siehe _deliver).
        await _deliver(config, client, chat_id, reply)


async def _handle_attachment(
    app: web.Application, config: Config, client: OpenWAClient,
    chat_id: str, message_id: str, caption: str,
    media: tuple[bytes, str, str] | None = None,
) -> None:
    """Bilder: erst auf Personen-Profil prüfen (LinkedIn-Capture), dann auf
    Event-Screenshot (Instagram/Flyer -> Kalender), sonst wie PDFs an den
    Admin-Agent (Vision, z.B. Rechnungen)."""
    if media is None:
        media = await client.fetch_media(chat_id, message_id)
    if media is None:
        await client.send_text(chat_id, "📎 Ich konnte die Datei nicht laden – schick sie bitte nochmal.")
        return
    data, mime, filename = media

    if mime not in ("application/pdf", "image/jpeg", "image/png", "image/webp"):
        reply = "📎 Dieses Dateiformat kann ich (noch) nicht lesen – schick mir Fotos oder PDFs."
        await client.send_text(chat_id, reply)
        _log(config, "out", "text", reply)
        return

    _log(config, "in", "attachment", f"{filename} ({mime})")

    if mime != "application/pdf":
        from core import contacts

        try:
            contact = await asyncio.to_thread(contacts.extract_profile, config, data, mime)
        except Exception:
            logger.exception("Kontakt-Erkennung fehlgeschlagen — normaler Dokument-Flow")
            contact = None
        if contact is not None:
            # Immer erst nachfragen — eine Caption wird als Vorab-Kontext gemerkt,
            # ersetzt aber nicht die Antwort des Nutzers auf die Fragen.
            if caption.strip():
                contact["context0"] = caption.strip()
            reply = await _stage_contact(app, config, client, chat_id, contact)
            await client.send_text(chat_id, reply)
            _log(config, "out", "text", reply)
            return

        from core import events

        try:
            event = await asyncio.to_thread(events.extract_event, config, data, mime)
        except Exception:
            logger.exception("Event-Erkennung fehlgeschlagen — normaler Dokument-Flow")
            event = None
        if event is not None:
            reply = await _stage_event(app, config, chat_id, event, caption)
            await client.send_text(chat_id, reply)
            _log(config, "out", "text", reply)
            return

    from agents import admin

    try:
        reply = await asyncio.to_thread(admin.process_document, config, data, filename, mime)
    except Exception:
        logger.exception("Dokument-Verarbeitung fehlgeschlagen")
        reply = "⚠️ Ich konnte das Dokument nicht verarbeiten. Versuch es bitte nochmal."
    await client.send_text(chat_id, reply)
    _log(config, "out", "text", reply)


# ------------------------------------------------------------------ Webhook

def _verify_signature(secret: str, raw: bytes, header: str) -> bool:
    expected = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(header, expected)


async def _handle_webhook(request: web.Request) -> web.Response:
    config: Config = request.app["config"]
    raw = await request.read()

    if config.openwa_webhook_secret:
        header = request.headers.get("X-OpenWA-Signature", "")
        if not _verify_signature(config.openwa_webhook_secret, raw, header):
            logger.warning("WhatsApp: Webhook mit ungültiger Signatur abgelehnt")
            return web.Response(status=401)

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return web.Response(status=400)

    if payload.get("event") == "message.received":
        # Doppelte Zustellungen (OpenWA-Retries) über den idempotencyKey abfangen
        seen: OrderedDict = request.app["seen"]
        key = payload.get("idempotencyKey") or (payload.get("data") or {}).get("id")
        if key:
            if key in seen:
                return web.json_response({"ok": True})
            seen[key] = None
            while len(seen) > 500:
                seen.popitem(last=False)
        # Sofort 200 antworten, Verarbeitung läuft im Hintergrund weiter
        task = asyncio.create_task(_process(request.app, payload))
        request.app["tasks"].add(task)
        task.add_done_callback(request.app["tasks"].discard)

    return web.json_response({"ok": True})


# -------------------------------------------------------------------- Start

class WhatsAppChannel:
    """Laufender WhatsApp-Kanal: Webhook-Server + Client für proaktive Nachrichten."""

    def __init__(self, runner: web.AppRunner, client: OpenWAClient, config: Config,
                 app: web.Application) -> None:
        self._runner = runner
        self._client = client
        self._config = config
        self.app = app
        # Proaktive Nachrichten gehen ausschließlich an die freigegebene Nummer
        self.chat_id = f"{_digits(config.whatsapp_allowed_number)}@c.us"

    async def notify(self, text: str) -> None:
        """Proaktive Nachricht an den Nutzer selbst (nie an andere) – Fehler stören den Bot nicht."""
        try:
            await self._client.send_text(self.chat_id, text)
            _log(self._config, "out", "text", text)
        except Exception:
            logger.exception("WhatsApp: Benachrichtigung fehlgeschlagen")

    async def offer_signup(self, events: list[dict]) -> bool:
        """Events vorschlagen und die Antwort abwarten (Ja = Emil meldet an)."""
        from core import signup

        frage = signup.stage(self.app, self.chat_id, events)
        if not frage:
            return False
        await self.notify(frage)
        return True

    async def cleanup(self) -> None:
        await self._runner.cleanup()


def is_configured(config: Config) -> bool:
    return bool(config.openwa_base_url and config.openwa_api_key and config.whatsapp_session)


async def start_whatsapp(config: Config) -> WhatsAppChannel | None:
    """WhatsApp-Kanal starten. Gibt None zurück, wenn er nicht konfiguriert ist."""
    if not is_configured(config):
        logger.info("WhatsApp-Kanal aus (OPENWA_BASE_URL/OPENWA_API_KEY/WHATSAPP_SESSION fehlen)")
        return None
    if not config.whatsapp_allowed_number:
        logger.warning(
            "WhatsApp-Kanal aus: WHATSAPP_ALLOWED_NUMBER fehlt – "
            "ohne Whitelist wird der Kanal aus Sicherheitsgründen nicht gestartet."
        )
        return None

    client = OpenWAClient(config)
    await client.start()
    webhook_url = f"http://{config.openwa_webhook_host}:{config.openwa_webhook_port}{WEBHOOK_PATH}"
    await client.ensure_webhook(webhook_url, config.openwa_webhook_secret)

    app = web.Application()
    app["config"] = config
    app["client"] = client
    app["seen"] = OrderedDict()
    app["tasks"] = set()
    app["lid_cache"] = {}
    app.router.add_post(WEBHOOK_PATH, _handle_webhook)

    async def _cleanup(app: web.Application) -> None:
        await client.close()

    app.on_cleanup.append(_cleanup)

    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, config.openwa_webhook_bind, config.openwa_webhook_port)
    await site.start()
    logger.info(
        "WhatsApp-Kanal läuft: Webhook auf %s, erlaubte Nummer endet auf …%s",
        webhook_url, config.whatsapp_allowed_number[-4:],
    )
    return WhatsAppChannel(runner, client, config, app)


async def _main() -> None:
    """Standalone-Betrieb für Tests: python -m bot.whatsapp_openwa"""
    from core.config import load_config
    from core.logging_setup import setup_logging

    config = load_config()
    setup_logging(config)
    channel = await start_whatsapp(config)
    if channel is None:
        raise SystemExit("WhatsApp-Kanal nicht konfiguriert (siehe Log).")
    try:
        await asyncio.Event().wait()
    finally:
        await channel.cleanup()


if __name__ == "__main__":
    asyncio.run(_main())

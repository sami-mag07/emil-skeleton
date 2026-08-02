"""Telegram-Bot: Long Polling, Whitelist, Text + Voice rein/raus.

Schritt 2+: Jede Nachricht geht an den Orchestrator (agents/orchestrator.py),
der selbst antwortet oder an die Spezialisten-Agents delegiert. Eine
Hintergrund-Schleife verschickt fällige Erinnerungen und das Morgen-Briefing.
"""

from __future__ import annotations

import asyncio
import logging
import tempfile
import time
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.constants import ChatAction
from telegram.ext import (
    Application,
    ApplicationBuilder,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    filters,
)

from core import speech, tts
from core.config import Config
from db import message_log, store

logger = logging.getLogger(__name__)


def _log(config: Config, direction: str, kind: str, content: str) -> None:
    """Nachricht ins Dashboard-Log schreiben – Fehler dürfen den Bot nie stören."""
    try:
        message_log.log_message(config.db_path, "telegram", direction, kind, content)
    except Exception:
        logger.exception("Message-Log fehlgeschlagen")


# ---------------------------------------------------------------- Whitelist

def is_allowed(user_id: int | None, allowed_user_id: int) -> bool:
    """Nur die konfigurierte Telegram-User-ID darf den Bot benutzen."""
    return user_id is not None and user_id == allowed_user_id


def _gate(update: Update, config: Config) -> bool:
    """True = Nachricht verarbeiten. Fremde Nutzer werden still ignoriert,
    aber geloggt (hilft beim Herausfinden der eigenen ID)."""
    user = update.effective_user
    user_id = user.id if user else None
    if is_allowed(user_id, config.allowed_user_id):
        return True
    logger.warning(
        "Nachricht von nicht erlaubtem Nutzer ignoriert: id=%s name=%s",
        user_id, user.full_name if user else "?",
    )
    return False


# ----------------------------------------------------------- Orchestrator

async def respond(text: str, config: Config) -> str:
    """Nachricht durch den Orchestrator verarbeiten (blockierend -> Thread)."""
    from agents import orchestrator

    try:
        return await asyncio.to_thread(orchestrator.handle, text, config)
    except Exception:
        logger.exception("Orchestrator fehlgeschlagen")
        return "⚠️ Da ist bei der Verarbeitung etwas schiefgelaufen. Versuch es bitte nochmal."


# ------------------------------------------------------------------ Handler

def _config(context: ContextTypes.DEFAULT_TYPE) -> Config:
    return context.application.bot_data["config"]


async def cmd_start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _config(context)
    if not _gate(update, config):
        return
    _log(config, "in", "system", "/start")
    greeting = (
        "👋 Hallo! Ich bin dein persönlicher Assistent.\n\n"
        "Das kann ich:\n"
        "📅 Termine anlegen & Kalender checken\n"
        "📧 E-Mails lesen & zusammenfassen\n"
        "📝 To-dos, Ideen & Notizen merken (auch in Obsidian)\n"
        "⏰ Erinnerungen („erinnere mich in 2 Stunden an…“)\n"
        "🔎 Websuche mit Quellen\n"
        "🧾 Rechnungen per Foto/PDF erfassen\n\n"
        "Schick mir Text oder eine Sprachnachricht – bei Sprache antworte ich auch mit Sprache. "
        f"Jeden Morgen um {config.briefing_hour}:00 bekommst du dein Briefing. ☀️"
    )
    await update.message.reply_text(greeting)
    _log(config, "out", "text", greeting)


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _config(context)
    if not _gate(update, config):
        return
    _log(config, "in", "text", update.message.text)
    await update.message.chat.send_action(ChatAction.TYPING)
    reply = await respond(update.message.text, config)
    await _deliver_reply(update, config, reply)


async def handle_voice(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    config = _config(context)
    if not _gate(update, config):
        return

    message = update.message
    await message.chat.send_action(ChatAction.TYPING)

    with tempfile.TemporaryDirectory(prefix="tg-agent-") as tmp:
        tmp_dir = Path(tmp)

        # 1) Voice-Datei laden und lokal transkribieren
        audio_path = tmp_dir / "voice.oga"
        tg_file = await context.bot.get_file(message.voice.file_id)
        await tg_file.download_to_drive(audio_path)

        transcript = await asyncio.to_thread(
            speech.transcribe, audio_path, config.whisper_model, config.whisper_language
        )
        if not transcript:
            await message.reply_text("🤔 Ich konnte in der Sprachnachricht nichts verstehen.")
            return
        _log(config, "in", "voice", transcript)

        # 2) Antwort holen und zustellen – kein Transkript-Echo, Audio nur
        #    wenn der Nutzer ausdrücklich danach gefragt hat ([[AUDIO]]-Marker)
        reply = await respond(transcript, config)
        await _deliver_reply(update, config, reply)


async def _deliver_reply(update: Update, config, reply: str) -> None:
    """Antwort als Text schicken – oder als Sprachnachricht, wenn der
    Orchestrator [[AUDIO]] gesetzt hat (der Nutzer hat explizit Audio verlangt)."""
    message = update.message
    wants_audio, text = tts.split_audio_marker(reply)
    if wants_audio:
        spoken = tts.plain_for_speech(text)
        if spoken:
            try:
                await message.chat.send_action(ChatAction.RECORD_VOICE)
                with tempfile.TemporaryDirectory(prefix="tg-tts-") as tmp:
                    mp3_path = Path(tmp) / "reply.mp3"
                    await tts.synthesize(spoken, mp3_path, config.tts_voice, config=config)
                    with open(mp3_path, "rb") as f:
                        await message.reply_voice(f)
                _log(config, "out", "voice", spoken)
                return
            except Exception:
                logger.exception("Audio-Antwort fehlgeschlagen – sende stattdessen Text")
    await message.reply_text(text)
    _log(config, "out", "text", text)


async def handle_attachment(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Fotos/PDFs (z.B. Rechnungen) gehen an den Admin-Agent (Vision)."""
    config = _config(context)
    if not _gate(update, config):
        return

    message = update.message
    if message.photo:
        tg_file = await context.bot.get_file(message.photo[-1].file_id)  # größte Auflösung
        filename, mime = "foto.jpg", "image/jpeg"
    else:
        doc = message.document
        mime = doc.mime_type or ""
        if mime not in ("application/pdf", "image/jpeg", "image/png", "image/webp"):
            reply = "📎 Dieses Dateiformat kann ich (noch) nicht lesen – schick mir Fotos oder PDFs."
            await message.reply_text(reply)
            _log(config, "out", "text", reply)
            return
        tg_file = await context.bot.get_file(doc.file_id)
        filename = doc.file_name or "dokument"

    _log(config, "in", "attachment", f"{filename} ({mime})")
    await message.chat.send_action(ChatAction.TYPING)

    data = bytes(await tg_file.download_as_bytearray())
    from agents import admin

    try:
        reply = await asyncio.to_thread(admin.process_document, config, data, filename, mime)
    except Exception:
        logger.exception("Dokument-Verarbeitung fehlgeschlagen")
        reply = "⚠️ Ich konnte das Dokument nicht verarbeiten. Versuch es bitte nochmal."
    await message.reply_text(reply)
    _log(config, "out", "text", reply)


async def on_error(update: object, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Kein Fehler darf den Bot crashen – loggen und kurz Bescheid geben."""
    logger.exception("Fehler bei der Verarbeitung eines Updates", exc_info=context.error)
    if isinstance(update, Update) and update.effective_message:
        try:
            await update.effective_message.reply_text(
                "⚠️ Da ist etwas schiefgelaufen. Versuch es bitte nochmal – Details stehen im Log."
            )
        except Exception:
            logger.exception("Konnte Fehlermeldung nicht senden")


# ------------------------------------- Erinnerungen & Morgen-Briefing

async def _background_loop(app: Application) -> None:
    """Alle 30s: fällige Erinnerungen verschicken; zur Briefing-Stunde das Briefing;
    alle ~5 Min. neue E-Mails auf Termine prüfen. Alles geht an Telegram und –
    falls der Kanal läuft – zusätzlich an WhatsApp (nur an die freigegebene Nummer)."""
    config: Config = app.bot_data["config"]
    tz = ZoneInfo(config.timezone)
    # Bei Start nach der Briefing-Stunde: heutiges Briefing nicht nachholen
    last_briefing_date: str | None = (
        datetime.now(tz).strftime("%Y-%m-%d")
        if datetime.now(tz).hour >= config.briefing_hour else None
    )
    last_manager_date: str | None = last_briefing_date
    # Bei Start am Freitag nach 17 Uhr: heutigen Report nicht nachholen
    last_finreport_date: str | None = (
        datetime.now(tz).strftime("%Y-%m-%d")
        if datetime.now(tz).weekday() == 4 and datetime.now(tz).hour >= 17 else None
    )
    email_tick = 0
    luma_tick = 999   # beim Start einmal sofort abgleichen

    async def _send_all(text: str) -> None:
        await app.bot.send_message(chat_id=config.allowed_user_id, text=text)
        _log(config, "out", "text", text)
        whatsapp = app.bot_data.get("whatsapp")
        if whatsapp is not None:
            await whatsapp.notify(text)

    while True:
        try:
            # Fällige Erinnerungen
            due = await asyncio.to_thread(store.due_reminders, config.db_path, time.time())
            for r in due:
                await _send_all(f"Erinnerung: {r['text']}")
                await asyncio.to_thread(store.mark_reminder_sent, config.db_path, r["id"])

            # Laufzeit-Einstellungen (Dashboard) pro Runde frisch lesen
            from core import settings as runtime_settings
            s = runtime_settings.load(config)

            # Morgen-Briefing (einmal pro Tag, zur eingestellten Stunde)
            now = datetime.now(tz)
            today = now.strftime("%Y-%m-%d")
            briefing_hour = int(s.get("briefing_hour", config.briefing_hour))
            if (
                s.get("briefing_enabled", True)
                and now.hour == briefing_hour
                and last_briefing_date != today
            ):
                last_briefing_date = today
                from core import briefing

                await _send_all(await asyncio.to_thread(briefing.build_briefing, config, s))

            # Manager: einmal täglich Tasks aus To-dos machen + Events scouten
            if last_manager_date != today and now.hour >= briefing_hour:
                last_manager_date = today
                from core import manager

                new_tasks: list = []
                if s.get("manager_enabled", True):
                    new_tasks += await asyncio.to_thread(manager.generate_tasks, config)
                if s.get("event_scout_enabled", False):
                    events = await asyncio.to_thread(manager.scan_events, config)
                    new_tasks += events
                    # Events mit Link direkt zur Anmeldung anbieten: sagt der Nutzer Ja,
                    # meldet Emil ihn an und holt den Termin in den Kalender.
                    whatsapp = app.bot_data.get("whatsapp")
                    if whatsapp is not None and events:
                        await whatsapp.offer_signup(events)
                if new_tasks:
                    lines = "\n".join(f"• {t['title']}" for t in new_tasks[:6])
                    await _send_all(
                        f"Dein Manager hat {len(new_tasks)} neue Tasks für dich:\n{lines}\n"
                        "Details & Abhaken im Dashboard."
                    )

            # Luma: angemeldete Events in den Kalender holen (Takt aus den
            # Einstellungen, Standard alle 3 Stunden)
            luma_tick += 1
            if luma_tick >= max(1, int(s.get("luma_sync_hours", 3))) * 120:  # 120 x 30s = 1 h
                luma_tick = 0
                if s.get("luma_sync_enabled", True) and (s.get("luma_ical_url") or "").strip():
                    from core import eventsync

                    result = await asyncio.to_thread(eventsync.sync, config, s)
                    note = eventsync.message(result)
                    if note:
                        await _send_all(note)

            # E-Mail-Wächter: neue Mails mit Terminen -> Kalender + kurze Info
            email_tick += 1
            if email_tick >= 10:  # 10 x 30s = alle 5 Minuten
                email_tick = 0
                if s.get("wf_email_watch", True):
                    from core import email_watch

                    for note in await asyncio.to_thread(email_watch.check, config):
                        await _send_all(note)

                # Budget-Warnungen: 80 %/100 % je Kategorie, einmal pro Monat
                for a in await asyncio.to_thread(store.check_budget_alerts, config.db_path):
                    await _send_all(
                        f"Budget {a['category']}: {a['spent']:.2f} € von "
                        f"{a['budget']:.2f} € ausgegeben ({a['level']} % erreicht)."
                    )

            # Freitags-Finanzreport (17 Uhr, einmal pro Woche)
            if (
                now.weekday() == 4 and now.hour >= 17
                and last_finreport_date != today
            ):
                last_finreport_date = today
                from core import finreport

                report = await asyncio.to_thread(finreport.build_report, config)
                if report:
                    await _send_all(report)
        except Exception:
            logger.exception("Hintergrund-Schleife: Fehler (läuft weiter)")

        await asyncio.sleep(30)


# -------------------------------------------------------------- Application

async def _post_init(app: Application) -> None:
    """Dashboard, WhatsApp-Kanal + Hintergrund-Schleife zusammen mit dem Bot starten."""
    from bot.whatsapp_openwa import start_whatsapp
    from web.dashboard import start_dashboard

    app.bot_data["dashboard_runner"] = await start_dashboard(
        app.bot_data["config"], mode="bot"
    )
    try:
        app.bot_data["whatsapp"] = await start_whatsapp(app.bot_data["config"])
    except Exception:
        logger.exception("WhatsApp-Kanal konnte nicht starten (Telegram läuft weiter)")
    app.bot_data["background_task"] = asyncio.create_task(_background_loop(app))


async def _post_shutdown(app: Application) -> None:
    task = app.bot_data.get("background_task")
    if task is not None:
        task.cancel()
    for key in ("dashboard_runner", "whatsapp"):
        runner = app.bot_data.get(key)
        if runner is not None:
            await runner.cleanup()


def build_application(config: Config) -> Application:
    app = (
        ApplicationBuilder()
        .token(config.telegram_bot_token)
        .post_init(_post_init)
        .post_shutdown(_post_shutdown)
        .build()
    )
    app.bot_data["config"] = config

    app.add_handler(CommandHandler("start", cmd_start))
    app.add_handler(MessageHandler(filters.VOICE, handle_voice))
    app.add_handler(MessageHandler(filters.PHOTO | filters.Document.ALL, handle_attachment))
    app.add_handler(MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text))
    app.add_error_handler(on_error)

    return app

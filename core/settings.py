"""Laufzeit-Einstellungen (Customizing) — liegen in data/settings.json.

Anders als die .env (Secrets, Infrastruktur) sind das Verhaltens-Einstellungen,
die der Nutzer im Dashboard ändern kann: Persona, Ton, eigene Anweisungen, Modelle.
Sie werden pro Nachricht frisch geladen — Änderungen gelten sofort, ohne
Neustart, für alle Kanäle (WhatsApp, Telegram, Dashboard-Testchat).

Keine Secrets in dieser Datei bzw. in settings.json — die bleiben in der .env.
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

from core.config import Config

logger = logging.getLogger(__name__)

DEFAULTS: dict = {
    # Persona
    "assistant_name": "",            # leer = kein eigener Name
    "tone": "freundlich",            # freundlich | knapp | ausfuehrlich
    "reply_length": "kurz",          # kurz | mittel | lang
    "use_emojis": True,
    "custom_instructions": "",       # Freitext, wird 1:1 in den System-Prompt gehängt
    # Technik (leer = Wert aus der .env)
    "orchestrator_model": "",
    "agent_model": "",
    "history_limit": 12,             # wie viele vergangene Nachrichten als Gedächtnis
    # Workflows (fest eingebaute)
    "briefing_enabled": True,
    "briefing_hour": 8,
    # Briefing-Inhalte einzeln schaltbar (Dashboard → Anpassen)
    "briefing_calendar": True,
    "briefing_emails": True,
    "briefing_todos": False,
    "briefing_tasks": False,         # Vorschläge des Managers (ohne Events)
    "briefing_parcels": True,        # Pakete, die gerade unterwegs sind
    "briefing_invoices": True,
    # Briefing-Länge & Feinschliff (Dashboard → Anpassen → Morgen-Briefing)
    "briefing_detail": "kompakt",    # ultrakurz | kompakt | ausfuehrlich
    "briefing_greeting": True,       # "Guten Morgen <Name>!" voranstellen (OWNER_NAME)
    "briefing_cal_days": 2,          # Termine über wie viele Tage (1 = nur heute)
    "briefing_cal_location": False,  # Ort hinter den Termin schreiben
    "briefing_mail_max": 3,          # wie viele Mails maximal aufgelistet werden
    "briefing_mail_filter": True,    # Newsletter, Belege & Werbung rausfiltern
    "briefing_todo_max": 3,          # wie viele To-dos maximal aufgelistet werden
    "briefing_task_max": 3,          # wie viele Task-Vorschläge maximal gelistet werden
    "wf_email_watch": True,          # E-Mail-Wächter (alle 5 Min.)
    "wf_parcels": True,              # Paket-Radar: Sendungsnummern aus Mails verfolgen
    "manager_enabled": True,         # Manager macht täglich Tasks aus To-dos & Co.
    "event_scout_enabled": False,    # Luma-Events scannen
    # Luma: angemeldete Events automatisch in den Kalender holen
    "luma_sync_enabled": True,
    "luma_ical_url": "",             # persönlicher Feed aus Luma → Settings → Calendar Sync
    "luma_sync_hours": 3,            # wie oft nachgeschaut wird
    # Anmelde-Profil: damit füllt Emil Pflichtfragen in Event-Formularen aus
    "signup_linkedin": "",
    "signup_website": "",
    "signup_city": "",
    "signup_about": "",             # ein bis zwei Sätze: wer du bist, woran du baust
    "signup_role": "",              # z.B. Founder, Student, Engineer
    "signup_motivation": "",        # warum du auf Events gehst (für Auswahlfragen)
    "signup_accept_terms": True,    # darf Emil Teilnahmebedingungen anhaken?
    # Manager-Verhalten
    "manager_autonomy": "ask",       # ask = erst fragen | auto = eigenständig handeln
    "interests": "",                 # wer der Nutzer ist / was zu ihm passt (für Tasks & Events)
    "luma_urls": "",                 # Luma-/ICS-Kalender-URLs, eine pro Zeile
    # Eigene Regeln ("wenn X, dann Y") — fließen in den System-Prompt
    "workflows": [],                 # [{"name","trigger","action","active"}]
    # Tool-Katalog: Nicht-Geheimes pro Tool ({"notion": {"workspace": "..."}}).
    # Secrets (Keys/Tokens) gehören NIE hierher, sondern in die .env.
    "integrations": {},
}

_SECRET_HINTS = ("key", "token", "secret", "password", "passwort")

_INT_RANGES = {
    "history_limit": (0, 50),
    "briefing_hour": (0, 23),
    "briefing_cal_days": (1, 7),
    "briefing_mail_max": (0, 10),
    "briefing_todo_max": (0, 10),
    "briefing_task_max": (0, 10),
    "luma_sync_hours": (1, 24),
}
_ENUMS = {
    "tone": ("freundlich", "knapp", "ausfuehrlich"),
    "reply_length": ("kurz", "mittel", "lang"),
    "manager_autonomy": ("ask", "auto"),
    "briefing_detail": ("ultrakurz", "kompakt", "ausfuehrlich"),
}

_TONE_TEXT = {
    "freundlich": "Sprich freundlich und locker, wie ein guter Freund, der mitdenkt.",
    "knapp": "Antworte knapp und professionell, ohne Füllwörter und Floskeln.",
    "ausfuehrlich": "Antworte ausführlich, erkläre Zusammenhänge und nenne Optionen.",
}

_LENGTH_TEXT = {
    "kurz": "Halte Antworten kurz — meist 1-3 Sätze, wie in einem Chat üblich.",
    "mittel": "Antworten dürfen ein kurzer Absatz sein, aber komm schnell zum Punkt.",
    "lang": "Antworten dürfen ausführlich sein, wenn das Thema es hergibt.",
}


def settings_path(config: Config | None = None) -> Path:
    """settings.json liegt neben der Datenbank (data/)."""
    if config is not None:
        return config.db_path.parent / "settings.json"
    return Path(os.getenv("DB_PATH", "data/assistant.db")).parent / "settings.json"


def load(config: Config | None = None) -> dict:
    """Einstellungen laden; fehlende/kaputte Datei ergibt die Defaults."""
    path = settings_path(config)
    data: dict = {}
    try:
        if path.exists():
            data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        logger.exception("settings.json unlesbar — nutze Defaults")
    return {**DEFAULTS, **_validate(data)}


def save(updates: dict, config: Config | None = None) -> dict:
    """Nur bekannte Felder übernehmen, validieren und atomar schreiben."""
    merged = {**load(config), **_validate(updates)}
    path = settings_path(config)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(merged, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)
    return merged


def _validate_workflows(value) -> list[dict]:
    """Eigene Regeln: Liste von {name, trigger, action, active}, max 30 Stück."""
    out = []
    if not isinstance(value, list):
        return out
    for wf in value[:30]:
        if not isinstance(wf, dict):
            continue
        name = str(wf.get("name", "")).strip()[:120]
        trigger = str(wf.get("trigger", "")).strip()[:500]
        action = str(wf.get("action", "")).strip()[:500]
        if not (trigger and action):
            continue
        out.append({
            "name": name or "Regel",
            "trigger": trigger,
            "action": action,
            "active": bool(wf.get("active", True)),
        })
    return out


def _validate_integrations(value) -> dict:
    """Tool-Configs: {tool: {feld: wert}}, nur Strings, keine Secret-Felder."""
    out: dict = {}
    if not isinstance(value, dict):
        return out
    for tool, cfg in list(value.items())[:30]:
        if not isinstance(cfg, dict):
            continue
        clean = {}
        for field, val in list(cfg.items())[:10]:
            field = str(field).strip()[:60]
            if any(hint in field.lower() for hint in _SECRET_HINTS):
                continue  # Secrets gehören in die .env, nicht in settings.json
            clean[field] = str(val).strip()[:500]
        out[str(tool).strip()[:60]] = clean
    return out


def validate(data: dict) -> dict:
    """Öffentlicher Alias — z.B. für die Briefing-Vorschau im Dashboard."""
    return _validate(data)


def _validate(data: dict) -> dict:
    """Unbekannte Felder verwerfen, Typen erzwingen, Wertebereiche begrenzen."""
    out: dict = {}
    if not isinstance(data, dict):
        return out
    for key, value in data.items():
        if key not in DEFAULTS:
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            out[key] = bool(value)
        elif isinstance(default, int):
            lo, hi = _INT_RANGES.get(key, (0, 50))
            try:
                out[key] = max(lo, min(hi, int(value)))
            except (TypeError, ValueError):
                continue
        elif isinstance(default, list):
            out[key] = _validate_workflows(value)
        elif isinstance(default, dict):
            out[key] = _validate_integrations(value)
        else:
            out[key] = str(value).strip()[:4000]
    for key, allowed in _ENUMS.items():
        if key in out and out[key] not in allowed:
            out.pop(key)
    return out


# ------------------------------------------------- Anwendung der Einstellungen

def persona_block(s: dict) -> str:
    """Persona-Absatz für den System-Prompt des Orchestrators."""
    lines = ["", "Stil-Vorgaben (im Dashboard eingestellt):"]
    if s["assistant_name"]:
        lines.append(f"- Du heißt {s['assistant_name']} und stellst dich auch so vor.")
    lines.append(f"- {_TONE_TEXT[s['tone']]}")
    lines.append(f"- {_LENGTH_TEXT[s['reply_length']]}")
    if s["use_emojis"]:
        lines.append("- Passende Emojis sind erlaubt, aber sparsam.")
    else:
        lines.append("- Verwende keine Emojis.")
    if s["custom_instructions"]:
        lines.append("")
        lines.append("Zusätzliche Anweisungen des Nutzers (haben Vorrang):")
        lines.append(s["custom_instructions"])
    active_wfs = [wf for wf in s.get("workflows", []) if wf.get("active")]
    if active_wfs:
        lines.append("")
        lines.append("Automatisierungs-Regeln des Nutzers (halte dich daran, wenn die Situation passt):")
        for wf in active_wfs:
            lines.append(f"- {wf['name']}: Wenn {wf['trigger']}, dann {wf['action']}")
    if s.get("interests"):
        lines.append("")
        lines.append(f"Über deinen Nutzer (für passende Empfehlungen): {s['interests']}")
    return "\n".join(lines)


def orchestrator_model(config: Config, s: dict | None = None) -> str:
    s = s if s is not None else load(config)
    return s["orchestrator_model"] or config.orchestrator_model


def agent_model(config: Config, s: dict | None = None) -> str:
    s = s if s is not None else load(config)
    return s["agent_model"] or config.agent_model


def history_limit(s: dict) -> int:
    return int(s["history_limit"])

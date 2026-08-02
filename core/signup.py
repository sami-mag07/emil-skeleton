"""Anmeldung zu Events: Vorschlag per WhatsApp, Anmeldung nach dem Ja des Nutzers.

Der Event-Scout findet passende Events. Statt nur einen Link zu schicken, merkt
Emil sich die Vorschläge kurz vor; antwortet der Nutzer mit Ja oder einer Nummer,
meldet Emil ihn bei Luma an. Der Kalendereintrag entsteht danach automatisch
über den Feed-Abgleich (core/eventsync.py), weil erst der Feed die verlässliche
Uhrzeit liefert.

Blockierende Teile über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path

from core import settings as runtime_settings
from core.config import Config
from integrations import luma

logger = logging.getLogger(__name__)

TTL_SECONDS = 60 * 60 * 6   # so lange bleibt ein Vorschlag beantwortbar
MAX_OFFERS = 5

_YES = ("ja", "jap", "jo", "jaa", "klar", "gerne", "mach", "melde", "anmelden",
        "buchen", "yes", "passt", "👍", "👍🏻", "👍🏼", "👍🏽", "👍🏾", "👍🏿", "🙏", "✅")
_NO = ("nein", "ne", "nö", "nope", "lass", "kein interesse", "nicht", "später")


def stage(app_state: dict, chat_id: str, events: list[dict]) -> str:
    """Vorschläge vormerken und die Frage formulieren."""
    events = [e for e in events if e.get("url")][:MAX_OFFERS]
    if not events:
        return ""
    app_state.setdefault("pending_signups", {})[chat_id] = {
        "events": events, "ts": time.time(),
    }
    if len(events) == 1:
        e = events[0]
        return (f"Das könnte was für dich sein: {e['title']}"
                + (f" ({e['when']})" if e.get("when") else "")
                + f"\n{e['url']}\nSoll ich dich anmelden? (Ja / Nein)")
    zeilen = [f"{i + 1}. {e['title']}" + (f" ({e['when']})" if e.get("when") else "")
              for i, e in enumerate(events)]
    return ("Passende Events gefunden:\n" + "\n".join(zeilen)
            + "\nSoll ich dich anmelden? Antworte mit der Nummer, mit „alle“ oder mit Nein.")


def is_fresh(pending: dict | None) -> bool:
    return bool(pending) and (time.time() - pending.get("ts", 0)) < TTL_SECONDS


def parse_choice(body: str, count: int) -> list[int] | None:
    """Antwort deuten.

    Rückgabe: Liste gewählter Indizes, leere Liste bei Nein, None wenn die
    Nachricht nichts mit der Frage zu tun hat (dann läuft sie normal weiter).
    """
    text = (body or "").strip().lower()
    if not text:
        return None
    if any(text.startswith(n) or text == n for n in _NO):
        return []
    if "alle" in text:
        return list(range(count))
    zahlen = [int(n) - 1 for n in re.findall(r"\b([1-9])\b", text)]
    zahlen = [i for i in zahlen if 0 <= i < count]
    if zahlen:
        return zahlen
    if any(w in text for w in _YES):
        return [0] if count == 1 else None   # „ja" allein ist bei Mehreren unklar
    return None


def register_and_sync(config: Config, event: dict) -> str:
    """Bei Luma anmelden und den Kalender nachziehen. Rückgabe: Antworttext."""
    from core import eventsync

    # Pflichtfragen im Formular aus dem Anmelde-Profil beantworten
    s = runtime_settings.load(config)
    info = luma.event_info(config, event.get("url", "")) or {}
    antworten, offen = build_answers(info.get("registration_questions") or [], s)
    if offen:
        return (f"{event['title']}: Diese Pflichtfragen kann ich nicht aus deinem "
                f"Profil beantworten: {', '.join(offen)}.\n{event.get('url', '')}")

    result = luma.register(config, event.get("url", ""), antworten)
    if not result["ok"]:
        if result["reason"] == "vom_mac":
            hand_over(config, event, antworten)
            return f"{event['title']}: {luma.REASON_TEXT['vom_mac']}"
        grund = luma.REASON_TEXT.get(result["reason"], luma.REASON_TEXT["fehler"])
        return f"{event['title']}: {grund}\n{event.get('url', '')}"

    # Nur eine bestätigte Anmeldung landet sofort im Kalender. Wartet das Event
    # noch auf die Freigabe des Gastgebers, taucht es erst danach im Feed auf.
    if result["reason"] != "angemeldet":
        return (f"{event['title']}: {luma.REASON_TEXT[result['reason']]} "
                "Sobald es durch ist, steht der Termin im Kalender.")

    sync = eventsync.sync(config)
    if sync["neu"] or sync["verschoben"]:
        return f"{event['title']}: angemeldet, Termin steht im Kalender."
    return (f"{event['title']}: angemeldet. Den Termin hole ich beim nächsten "
            "Abgleich in den Kalender.")

# ----------------------------------------------------- Formulare ausfüllen
# Viele Events verlangen Pflichtfragen (LinkedIn, Firma, „Was baust du gerade?").
# Emil beantwortet sie aus dem Anmelde-Profil, nie ausgedacht: fehlt ein Wert,
# bleibt die Frage offen und die Anmeldung wird nicht abgeschickt.

_LINKEDIN_WORTE = ("linkedin",)
_SOCIAL_WORTE = ("social", "profil", "profile", "twitter", "instagram")
_WEBSITE_WORTE = ("website", "company", "firma", "unternehmen", "url of the company")
_ORT_WORTE = ("city", "country", "stadt", "ort", "location", "wohnst")


def _passende_optionen(optionen: list[str], profil: str) -> list[str]:
    """Alle Optionen aus einer festen Liste, die zum Profil des Nutzers passen."""
    worte = [w.strip(".,;:") for w in profil.lower().replace(",", " ").split() if len(w) > 3]
    getroffen = [o for o in optionen if any(w in o.lower() for w in worte)]
    return getroffen


def _passende_option(optionen: list[str], profil: str) -> str | None:
    getroffen = _passende_optionen(optionen, profil)
    return getroffen[0] if getroffen else None


def build_answers(questions: list[dict], s: dict) -> tuple[list[dict], list[str]]:
    """Antworten für Lumas registration_answers bauen.

    Rückgabe: (antworten, offene Pflichtfragen). Ist die zweite Liste nicht leer,
    darf nicht abgeschickt werden.
    """
    linkedin = (s.get("signup_linkedin") or "").strip()
    website = (s.get("signup_website") or "").strip()
    stadt = (s.get("signup_city") or "").strip()
    ueber = (s.get("signup_about") or "").strip()
    rolle = (s.get("signup_role") or "").strip()
    motivation = (s.get("signup_motivation") or "").strip()
    profil = " ".join(x for x in (rolle, ueber) if x)

    antworten: list[dict] = []
    offen: list[str] = []
    for q in questions or []:
        typ = str(q.get("question_type", "")).lower()
        label = str(q.get("label", ""))
        low = label.lower()
        pflicht = bool(q.get("required"))
        wert: object = None

        if typ == "linkedin" or any(w in low for w in _LINKEDIN_WORTE):
            wert = linkedin
        elif typ == "terms":
            wert = True if s.get("signup_accept_terms", True) else None
        elif typ == "agree-check":
            wert = False              # Newsletter und Werbung bleiben aus
        elif typ in ("dropdown", "select", "multi-select", "multi_select"):
            # „Warum willst du teilnehmen?" beantwortet die Motivation, alles
            # andere (Rolle, Fachgebiet) das Profil.
            grundlage = f"{motivation} {profil}" if any(
                w in low for w in ("why", "warum", "motivation", "interest", "erwartest")) else profil
            option = _passende_option(list(q.get("options") or []), grundlage)
            if "multi" in typ:
                mehrere = _passende_optionen(list(q.get("options") or []), grundlage)
                wert = mehrere or None
            elif option:
                wert = option
        elif any(w in low for w in _WEBSITE_WORTE):
            wert = website
        elif any(w in low for w in _ORT_WORTE):
            wert = stadt
        elif typ == "url" or any(w in low for w in _SOCIAL_WORTE):
            wert = linkedin
        elif typ in ("text", "textarea", ""):
            wert = ueber

        if wert in (None, "", []):
            if pflicht:
                offen.append(label)
            continue
        antworten.append({"question_id": q.get("id"), "label": label,
                          "question_type": q.get("question_type"), "value": wert})
    return antworten, offen


def hand_over(config: Config, event: dict, answers: list[dict]) -> Path | None:
    """Anmeldung an den Rechner des Nutzers weiterreichen (data/signup-outbox).

    Die Mac-Bridge holt den Auftrag alle zwei Minuten ab und schickt ihn von
    dort. Das Cookie liegt mit im Auftrag, weil der Mac die .env nicht kennt;
    die Datei bekommt darum Rechte 600 und wird nach Erfolg gelöscht.
    """
    ordner = config.db_path.parent / "signup-outbox"
    ordner.mkdir(parents=True, exist_ok=True)
    name = re.sub(r"[^a-z0-9]+", "-", (event.get("url") or "job").lower())[-40:]
    pfad = ordner / f"signup-{name}.json"
    try:
        pfad.write_text(json.dumps({
            "url": event.get("url", ""),
            "title": event.get("title", ""),
            "answers": answers,
            "cookie": config.luma_session_cookie,
        }, ensure_ascii=False), encoding="utf-8")
        pfad.chmod(0o600)
    except OSError:
        logger.exception("Anmelde-Auftrag konnte nicht abgelegt werden")
        return None
    logger.info("Anmeldung an den Mac weitergereicht: %s", event.get("title"))
    return pfad

"""Kontakt-Erfassung: LinkedIn-Screenshot (+ Voice/Text-Kontext) -> Obsidian/Netzwerk.

Ablauf auf WhatsApp:
1. Der Nutzer schickt einen Screenshot eines Personen-Profils (LinkedIn o.ä.).
2. Vision extrahiert Name, Rolle, Firma, Ort. Ist es kein Personen-Profil,
   gibt extract_profile() None zurück und der normale Dokument-Flow übernimmt.
3. Der Adapter merkt sich den Kontakt kurz (pending) und stellt die Kontext-
   Fragen — die nächste Voice-/Text-Nachricht wird als Antwort übernommen.
   Eine Bildunterschrift landet als Vorab-Kontext in contact["context0"];
   kommt keine Antwort, legt der Adapter den Kontakt nach der TTL trotzdem ab.
4. save_contact() schreibt die Notiz nach Obsidian unter Netzwerk/ — ohne
   konfigurierten Vault wird sie in der Datenbank vorgemerkt (notes, kind
   'kontakt') und später von Hand übertragen.

Blockierende Funktionen über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import base64
import json
import logging
import re
import time
from datetime import datetime

from core import settings as runtime_settings
from core.config import Config
from core.llm import get_client
from db import store

logger = logging.getLogger(__name__)

PENDING_TTL_SECONDS = 15 * 60  # so lange wartet ein Kontakt auf seinen Kontext

_EXTRACT_PROMPT = """Du siehst einen Screenshot. Ist das ein Personen-Profil
(LinkedIn, Xing, Instagram, Visitenkarte o.ä.)?

Antworte NUR als JSON:
{"is_profile": true/false, "name": "...", "headline": "Rolle/Titel", "company": "...",
 "location": "...", "details": "1-2 Sätze mit allem sonst Erkennbaren (Ausbildung, Themen, gemeinsame Kontakte)",
 "tags": ["2-4 kurze deutsche Themen-Tags zur Person, kleingeschrieben, z.B. startup, nachhaltigkeit, sales"]}

Wenn es KEIN Personen-Profil ist: {"is_profile": false}"""


def extract_profile(config: Config, image: bytes, mime: str) -> dict | None:
    """Screenshot analysieren. None = kein Personen-Profil."""
    if config.mock_llm:
        return None
    client = get_client(config)
    b64 = base64.b64encode(image).decode()
    response = client.responses.create(
        model=runtime_settings.agent_model(config),
        input=[{"role": "user", "content": [
            {"type": "input_text", "text": _EXTRACT_PROMPT},
            {"type": "input_image", "image_url": f"data:{mime};base64,{b64}"},
        ]}],
    )
    raw = response.output_text.strip()
    if raw.startswith("```"):
        raw = raw[raw.find("{"): raw.rfind("}") + 1]
    try:
        info = json.loads(raw)
    except json.JSONDecodeError:
        logger.warning("Kontakt-Vision nicht parsebar: %s", raw[:200])
        return None
    if not info.get("is_profile") or not str(info.get("name", "")).strip():
        return None
    raw_tags = info.get("tags") if isinstance(info.get("tags"), list) else []
    return {
        "name": str(info.get("name", "")).strip()[:120],
        "headline": str(info.get("headline", "")).strip()[:200],
        "company": str(info.get("company", "")).strip()[:120],
        "location": str(info.get("location", "")).strip()[:120],
        "details": str(info.get("details", "")).strip()[:600],
        "tags": [str(t)[:40] for t in raw_tags if str(t).strip()][:5],
        "ts": time.time(),
    }


def parse_vcard(text: str) -> dict | None:
    """Geteilten WhatsApp-Kontakt (vCard-Text) in einen Kontakt übersetzen.

    Bei Mehrfach-Shares wird nur die erste Karte gelesen. None = keine vCard.
    """
    if "BEGIN:VCARD" not in text.upper():
        return None
    first_card = text.split("END:VCARD")[0]
    name, org, tels = "", "", []
    for raw_line in first_card.splitlines():
        key, _, value = raw_line.strip().partition(":")
        key = key.split(";", 1)[0].upper()
        value = value.strip()
        if not value:
            continue
        if key == "FN" and not name:
            name = value
        elif key == "ORG" and not org:
            org = value.replace(";", " ").strip()
        elif key == "TEL" and value not in tels:
            tels.append(value)
    if not name and not tels:
        return None
    return {
        "name": (name or tels[0])[:120],
        "headline": "",
        "company": org[:120],
        "location": "",
        "details": ("Telefon: " + ", ".join(tels))[:600] if tels else "",
        "ts": time.time(),
    }


def is_fresh(contact: dict | None) -> bool:
    return bool(contact) and (time.time() - contact.get("ts", 0)) < PENDING_TTL_SECONDS


def _clean_tag(tag: str) -> str:
    tag = tag.strip().lstrip("#").lower().replace(" ", "-")
    return re.sub(r"[^a-z0-9äöüß\-]", "", tag)


def build_note(contact: dict, context: str) -> str:
    """Markdown-Notiz im Stil des Netzwerk-Bereichs bauen.

    Pflicht: Frontmatter mit Tags + [[Netzwerk]]-Link direkt unter der
    Überschrift, damit jede Person im Netzwerk-Hub verknüpft ist.
    """
    today = datetime.now().strftime("%Y-%m-%d")
    tags = ["netzwerk", "kontakt"]
    for raw in contact.get("tags", []):
        tag = _clean_tag(raw)
        if tag and tag not in tags:
            tags.append(tag)
    lines = [
        "---",
        "type: kontakt",
        f"tags: [{', '.join(tags)}]",
        "---",
        "",
        f"# {contact['name']}",
        "[[Netzwerk]]",
    ]
    if contact.get("headline"):
        lines.append(f"- **Rolle:** {contact['headline']}")
    if contact.get("company"):
        lines.append(f"- **Firma:** {contact['company']}")
    if contact.get("location"):
        lines.append(f"- **Ort:** {contact['location']}")
    lines.append(f"- **Erfasst:** {today} (via WhatsApp/LinkedIn-Screenshot)")
    if contact.get("details"):
        lines += ["", "## Aus dem Profil", contact["details"]]
    if context:
        lines += ["", "## Kontext", context]
    return "\n".join(lines)


def save_contact(config: Config, contact: dict, context: str) -> str:
    """Notiz nach Obsidian/Netzwerk schreiben; ohne Vault in der DB vormerken."""
    note = build_note(contact, context)
    if config.obsidian_vault_path:
        try:
            from integrations import obsidian

            result = obsidian.create_note(config, contact["name"], note, folder="Netzwerk")
            return f"👤 {contact['name']} ist in deinem Netzwerk abgelegt ({result})"
        except Exception:
            logger.exception("Obsidian-Ablage fehlgeschlagen — merke Kontakt vor")
    store.add_note(config.db_path, note, kind="kontakt")
    return (f"👤 {contact['name']} ist vorgemerkt (Obsidian nicht erreichbar) — "
            "ich trage ihn nach, sobald es geht.")


def summary_line(contact: dict) -> str:
    parts = [contact["name"]]
    if contact.get("headline"):
        parts.append(contact["headline"])
    if contact.get("company"):
        parts.append(contact["company"])
    return " · ".join(parts)

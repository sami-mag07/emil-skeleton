"""Obsidian-Vault: Notizen suchen, lesen, neu anlegen.

Sicherheitsprinzip: Es werden NUR neue Dateien angelegt – bestehende Notizen
werden nie überschrieben oder verändert.
Blockierend – im Bot über asyncio.to_thread() aufrufen.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime
from pathlib import Path

from core.config import Config

logger = logging.getLogger(__name__)

_SKIP_DIRS = {".obsidian", ".trash", ".git"}


class ObsidianError(Exception):
    pass


def _vault(config: Config) -> Path:
    if not config.obsidian_vault_path or not config.obsidian_vault_path.exists():
        raise ObsidianError("Obsidian-Vault nicht konfiguriert oder Pfad existiert nicht.")
    return config.obsidian_vault_path


def _iter_notes(vault: Path):
    for path in vault.rglob("*.md"):
        if not any(part in _SKIP_DIRS for part in path.parts):
            yield path


def search_notes(config: Config, query: str, limit: int = 10) -> list[dict]:
    """Sucht in Dateinamen und Inhalten (case-insensitive). Dateinamen-Treffer zuerst."""
    vault = _vault(config)
    q = query.strip().lower()
    name_hits, content_hits = [], []
    for path in _iter_notes(vault):
        rel = str(path.relative_to(vault))
        if q in path.stem.lower():
            name_hits.append({"path": rel, "match": "Dateiname"})
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        idx = text.lower().find(q)
        if idx != -1:
            start = max(0, idx - 60)
            excerpt = re.sub(r"\s+", " ", text[start : idx + 120]).strip()
            content_hits.append({"path": rel, "match": f"…{excerpt}…"})
        if len(name_hits) >= limit:
            break
    return (name_hits + content_hits)[:limit]


def read_note(config: Config, rel_path: str, max_chars: int = 6000) -> str:
    vault = _vault(config)
    path = (vault / rel_path).resolve()
    if not str(path).startswith(str(vault.resolve())):
        raise ObsidianError("Pfad liegt außerhalb des Vaults.")
    if not path.exists():
        raise ObsidianError(f"Notiz nicht gefunden: {rel_path}")
    text = path.read_text(encoding="utf-8", errors="replace")
    return text[:max_chars] + ("\n…[gekürzt]" if len(text) > max_chars else "")


def create_note(config: Config, title: str, content: str, folder: str = "Inbox") -> str:
    """Legt eine NEUE Notiz an (überschreibt nie). Standard-Ablage: Inbox/."""
    vault = _vault(config)
    safe_title = re.sub(r'[\\/:*?"<>|]', "-", title).strip() or "Notiz"
    target_dir = (vault / folder).resolve()
    if not str(target_dir).startswith(str(vault.resolve())):
        raise ObsidianError("Ordner liegt außerhalb des Vaults.")
    target_dir.mkdir(parents=True, exist_ok=True)

    path = target_dir / f"{safe_title}.md"
    n = 2
    while path.exists():  # nie überschreiben – notfalls "Titel 2.md" etc.
        path = target_dir / f"{safe_title} {n}.md"
        n += 1

    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
    path.write_text(f"{content.rstrip()}\n\n---\n*Erstellt via Telegram-Agent, {stamp}*\n",
                    encoding="utf-8")
    rel = path.relative_to(vault)
    _copy_to_outbox(config, path, rel)
    logger.info("Obsidian-Notiz angelegt: %s", rel)
    return f"Notiz angelegt: {rel}"


def _copy_to_outbox(config: Config, path: Path, rel: Path) -> None:
    """Neue Notiz zusätzlich in die Outbox legen (data/obsidian-outbox).

    Auf dem Server ist der Vault nur ein Lese-Spiegel – die Mac-Bridge
    (scripts/emil_mac_bridge.sh) zieht die Outbox in den echten Vault und
    pusht den Vault zurück als Spiegel. Fehler hier dürfen das Anlegen der
    Notiz nie kaputt machen.
    """
    try:
        outbox = config.db_path.parent / "obsidian-outbox"
        target = outbox / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(path.read_bytes())
    except OSError:
        logger.exception("Konnte Notiz nicht in die Outbox kopieren: %s", rel)

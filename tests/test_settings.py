"""Tests für die Laufzeit-Einstellungen (core/settings.py)."""

from __future__ import annotations

import json

from core import settings


def _patch_path(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "settings_path", lambda config=None: tmp_path / "settings.json")


def test_load_ohne_datei_liefert_defaults(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    assert settings.load() == settings.DEFAULTS


def test_save_und_load_roundtrip(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    saved = settings.save({"assistant_name": "Jarvis", "tone": "knapp", "use_emojis": False})
    assert saved["assistant_name"] == "Jarvis"
    assert saved["tone"] == "knapp"
    assert saved["use_emojis"] is False
    assert settings.load() == saved


def test_save_verwirft_unbekannte_und_ungueltige_werte(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    saved = settings.save({
        "hack": "x",                 # unbekanntes Feld
        "tone": "boese",             # ungültiger Ton
        "history_limit": 999,        # wird auf 50 begrenzt
    })
    assert "hack" not in saved
    assert saved["tone"] == settings.DEFAULTS["tone"]
    assert saved["history_limit"] == 50


def test_kaputte_datei_faellt_auf_defaults_zurueck(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    (tmp_path / "settings.json").write_text("{kaputt", encoding="utf-8")
    assert settings.load() == settings.DEFAULTS


def test_persona_block_enthaelt_eigene_anweisungen():
    s = {**settings.DEFAULTS, "assistant_name": "Jarvis",
         "custom_instructions": "Nenn mich beim Vornamen.", "use_emojis": False}
    block = settings.persona_block(s)
    assert "Jarvis" in block
    assert "Nenn mich beim Vornamen." in block
    assert "keine Emojis" in block


def test_workflows_validierung(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    saved = settings.save({"workflows": [
        {"name": "Schule", "trigger": "Mail von der Schule", "action": "zusammenfassen", "active": True},
        {"trigger": "", "action": "kaputt"},          # ohne trigger -> verworfen
        "kein dict",                                   # falscher Typ -> verworfen
    ]})
    assert len(saved["workflows"]) == 1
    assert saved["workflows"][0]["name"] == "Schule"
    block = settings.persona_block(saved)
    assert "Mail von der Schule" in block


def test_briefing_hour_wird_begrenzt(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    assert settings.save({"briefing_hour": 99})["briefing_hour"] == 23
    assert settings.save({"briefing_hour": -3})["briefing_hour"] == 0


def test_modell_override(tmp_path, monkeypatch):
    _patch_path(monkeypatch, tmp_path)

    class Cfg:
        orchestrator_model = "gpt-4o-mini"
        agent_model = "gpt-4o"

    assert settings.orchestrator_model(Cfg()) == "gpt-4o-mini"  # leer = .env-Wert
    settings.save({"orchestrator_model": "gpt-5.1", "agent_model": "gpt-5.1"})
    assert settings.orchestrator_model(Cfg()) == "gpt-5.1"
    assert settings.agent_model(Cfg()) == "gpt-5.1"


def test_integrations_validierung_blockt_secrets(monkeypatch, tmp_path):
    _patch_path(monkeypatch, tmp_path)
    saved = settings.save({"integrations": {
        "notion": {"workspace": "Mein Workspace", "api_key": "sk-GEHEIM", "token": "x"},
    }})
    assert saved["integrations"]["notion"] == {"workspace": "Mein Workspace"}  # Secrets verworfen

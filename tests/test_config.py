import pytest

from core.config import DEFAULT_MODELS, ConfigError, load_config


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    """Relevante Umgebungsvariablen für jeden Test zurücksetzen."""
    for key in (
        "TELEGRAM_BOT_TOKEN", "TELEGRAM_ALLOWED_USER_ID", "OPENAI_API_KEY",
        "MOCK_LLM", "ORCHESTRATOR_MODEL", "AGENT_MODEL", "OBSIDIAN_VAULT_PATH",
    ):
        monkeypatch.delenv(key, raising=False)


def test_missing_token_raises(monkeypatch, tmp_path):
    with pytest.raises(ConfigError, match="TELEGRAM_BOT_TOKEN"):
        load_config(env_file=tmp_path / "leer.env")


def test_missing_user_id_raises(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "111:abc")
    with pytest.raises(ConfigError, match="TELEGRAM_ALLOWED_USER_ID"):
        load_config(env_file=tmp_path / "leer.env")


def test_valid_config(monkeypatch, tmp_path):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "111:abc")
    monkeypatch.setenv("TELEGRAM_ALLOWED_USER_ID", "42")
    monkeypatch.setenv("MOCK_LLM", "true")
    config = load_config(env_file=tmp_path / "leer.env")
    assert config.allowed_user_id == 42
    assert config.mock_llm is True
    assert config.orchestrator_model == DEFAULT_MODELS["orchestrator"]
    assert config.agent_model == DEFAULT_MODELS["agent"]
    assert config.obsidian_vault_path is None
    assert config.whisper_language == "de"

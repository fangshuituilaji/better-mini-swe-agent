"""Tests for structured provider configuration (~/.better-mini-swe-agent/settings.json)."""

import json

from minisweagent.config.providers import (
    BUILTIN_PROVIDER_PRESETS,
    ProviderConfig,
    SettingsFile,
    build_model_config_from_provider,
    format_litellm_model_name,
    get_active_provider,
    get_settings_path,
    load_settings,
    remove_provider,
    resolve_api_key,
    save_settings,
    set_active_provider,
    upsert_provider,
)
from minisweagent.models import get_model, get_model_name


def test_settings_round_trip_preserves_unknown_keys(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    assert get_settings_path() == settings_path

    raw = {
        "schema_version": 1,
        "active_provider": "magpie",
        "_magpie_prev_provider": "deepseek",
        "providers": {
            "magpie": {
                "name": "Magpie 本地网关",
                "protocol": "openai",
                "base_url": "http://127.0.0.1:3425/v1",
                "api_key": "magpie",
                "model": "auto",
                "_custom_tag": "keep-me",
            }
        },
    }
    settings_path.write_text(json.dumps(raw), encoding="utf-8")

    loaded = load_settings()
    assert isinstance(loaded, SettingsFile)
    assert loaded.active_provider == "magpie"
    save_settings(loaded)

    saved_raw = json.loads(settings_path.read_text(encoding="utf-8"))
    assert saved_raw["_magpie_prev_provider"] == "deepseek"
    assert saved_raw["providers"]["magpie"]["_custom_tag"] == "keep-me"


def test_builtin_presets_and_crud(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("BETTER_MINI_SETTINGS_PATH", str(settings_path))

    for key in ("deepseek", "openai", "anthropic", "gemini", "magpie", "cc-switch", "ollama"):
        assert key in BUILTIN_PROVIDER_PRESETS

    upsert_provider(
        "my-relay",
        ProviderConfig(
            name="我的中转",
            protocol="openai",
            base_url="https://relay.example.com/v1",
            api_key="sk-relay-123",
            model="gpt-5.4",
        ),
        activate=True,
    )
    assert get_active_provider()[0] == "my-relay"

    set_active_provider("magpie", model="claude-sonnet-4-5")
    pid, pcfg = get_active_provider()
    assert pid == "magpie"
    assert pcfg.model == "claude-sonnet-4-5"

    remove_provider("magpie")
    assert get_active_provider()[0] == "my-relay"


def test_format_litellm_model_name_and_build_config(monkeypatch):
    monkeypatch.setenv("CUSTOM_KEY", "sk-from-env")
    cfg = ProviderConfig(
        name="Relay",
        protocol="openai",
        base_url="https://relay.example.com/v1",
        api_key="${CUSTOM_KEY}",
        model="deepseek-chat",
        extra_headers={"X-Test": "1"},
    )
    assert resolve_api_key(cfg) == "sk-from-env"
    assert format_litellm_model_name(cfg) == "openai/deepseek-chat"
    assert format_litellm_model_name(ProviderConfig(name="A", protocol="anthropic", model="claude-sonnet-4-5")) == "anthropic/claude-sonnet-4-5"
    assert format_litellm_model_name(ProviderConfig(name="L", protocol="litellm", model="bedrock/claude-3")) == "bedrock/claude-3"

    built = build_model_config_from_provider("relay", cfg, base_config={"tools": ["bash"]})
    assert built["provider_id"] == "relay"
    assert built["model_name"] == "openai/deepseek-chat"
    assert built["cost_tracking"] == "ignore_errors"
    assert built["model_kwargs"]["api_base"] == "https://relay.example.com/v1"
    assert built["model_kwargs"]["api_key"] == "sk-from-env"
    assert built["model_kwargs"]["extra_headers"] == {"X-Test": "1"}
    assert built["tools"] == ["bash"]


def test_get_model_resolves_from_settings(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("MSWEA_MODEL_NAME", raising=False)

    upsert_provider(
        "custom-openai",
        ProviderConfig(
            name="Custom OpenAI",
            protocol="openai",
            base_url="http://127.0.0.1:3425/v1",
            api_key="magpie",
            model="gpt-5.4",
        ),
        activate=True,
    )
    assert get_model_name() == "openai/gpt-5.4"
    model = get_model(config={})
    assert model.config.model_name == "openai/gpt-5.4"
    assert model.config.provider_id == "custom-openai"
    assert model.config.model_kwargs["api_base"] == "http://127.0.0.1:3425/v1"
    assert model.config.cost_tracking == "ignore_errors"


def test_provider_reasoning_effort_defaults_and_override(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))

    assert ProviderConfig(name="Default").reasoning_effort == "high"
    set_active_provider("deepseek", reasoning_effort="max")
    _, pcfg = get_active_provider()
    assert pcfg.reasoning_effort == "max"

    built_default = build_model_config_from_provider("deepseek", pcfg)
    assert built_default["reasoning_effort"] == "max"

    built_override = build_model_config_from_provider("deepseek", pcfg, base_config={"reasoning_effort": "off"})
    assert built_override["reasoning_effort"] == "off"

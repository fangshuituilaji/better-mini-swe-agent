"""Tests for cross-platform read-only Magpie config discovery and model resolution."""

from __future__ import annotations

import io
import json
from unittest.mock import patch

from minisweagent.config.magpie import discover_magpie, find_magpie_config_dir
from minisweagent.config.providers import (
    build_model_config_from_provider,
    get_active_provider,
    has_configured_provider,
    load_settings,
    set_active_provider,
)
from minisweagent.models import get_model, get_model_name


def _write_sample_magpie_dir(magpie_dir, *, addr="127.0.0.1:4567"):
    magpie_dir.mkdir(parents=True, exist_ok=True)
    (magpie_dir / "gateway.json").write_text(json.dumps({"addr": addr}), encoding="utf-8")
    (magpie_dir / "applied.json").write_text(
        json.dumps({"codex": {"fields": {"model": "opencode-go/deepseek-v4.1-flash"}}}),
        encoding="utf-8",
    )
    (magpie_dir / "providers.json").write_text(
        json.dumps(
            {
                "providers": [
                    {"id": "zcode", "hidden": True, "key": ""},
                    {
                        "id": "deepseek",
                        "name": "DeepSeek",
                        "key": "sk-magpie-ds-secret",
                        "keyProtocol": "chat",
                        "chat": "https://api.deepseek.com/v1",
                        "anthropic": "https://api.deepseek.com/anthropic",
                        "models": ["deepseek-flash"],
                        "pickedFrom": ["deepseek-flash", "deepseek-v4-pro"],
                    },
                    {
                        "id": "opencode-go",
                        "name": "OpenCode Go",
                        "key": "oc-secret",
                        "keyProtocol": "anthropic",
                        "chat": "https://opencode.ai/inference/go/openai/v1",
                        "anthropic": "https://opencode.ai/inference/go/anthropic",
                        "models": ["deepseek-v4.1-flash"],
                    },
                ]
            }
        ),
        encoding="utf-8",
    )
    (magpie_dir / "plugin-providers.json").write_text(
        json.dumps(
            [
                {
                    "id": "zcode",
                    "name": "ZCode",
                    "signedIn": True,
                    "models": [{"id": "GLM-5.3-Flash", "name": "GLM-5.3-Flash", "context": 1_000_000}],
                }
            ]
        ),
        encoding="utf-8",
    )


def test_find_magpie_config_dir_cross_platform_and_hermetic(tmp_path, monkeypatch):
    settings_path = tmp_path / "mini_settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("MAGPIE_CONFIG_DIR", raising=False)
    # Isolated test env without MAGPIE_CONFIG_DIR should not pick up host ~/.config/magpie
    assert find_magpie_config_dir() is None

    # Explicit MAGPIE_CONFIG_DIR works
    magpie_dir = tmp_path / "magpie_cfg"
    _write_sample_magpie_dir(magpie_dir)
    monkeypatch.setenv("MAGPIE_CONFIG_DIR", str(magpie_dir))
    assert find_magpie_config_dir() == magpie_dir

    # Windows %APPDATA%\magpie discovery when MSWEA_SETTINGS_PATH is unset
    import sys

    monkeypatch.delenv("MSWEA_SETTINGS_PATH", raising=False)
    monkeypatch.delenv("MAGPIE_CONFIG_DIR", raising=False)
    monkeypatch.delitem(sys.modules, "pytest", raising=False)
    win_appdata = tmp_path / "WinAppData"
    _write_sample_magpie_dir(win_appdata / "magpie")
    monkeypatch.setenv("APPDATA", str(win_appdata))
    assert find_magpie_config_dir(platform="win32") == win_appdata / "magpie"


def test_discover_magpie_live_gateway_and_offline_fallback(tmp_path, monkeypatch):
    magpie_dir = tmp_path / "magpie"
    _write_sample_magpie_dir(magpie_dir, addr="127.0.0.1:4567")

    live_payload = {
        "data": [
            {
                "id": "deepseek/deepseek-flash",
                "magpie_label": "DeepSeek-V4.1-Flash · DeepSeek",
                "owned_by": "deepseek",
                "context_window": 1_048_576,
            },
            {
                "id": "opencode-go/deepseek-v4.1-flash",
                "display_name": "DeepSeek V4.1 Flash",
                "owned_by": "opencode-go",
                "context_window": 1_000_000,
            },
        ]
    }

    class FakeResp(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *args):
            self.close()

    with patch(
        "minisweagent.config.magpie.urllib.request.urlopen",
        return_value=FakeResp(json.dumps(live_payload).encode("utf-8")),
    ):
        disc = discover_magpie(magpie_dir, probe_gateway=True)
    assert disc is not None
    assert disc.gateway_online is True
    assert disc.gateway_base_url == "http://127.0.0.1:4567/v1"
    assert [m.id for m in disc.gateway_models] == ["deepseek/deepseek-flash", "opencode-go/deepseek-v4.1-flash"]
    assert disc.model_context_windows["deepseek/deepseek-flash"] == 1_048_576
    assert "magpie:deepseek" in disc.direct_providers
    assert disc.direct_providers["magpie:opencode-go"].protocol == "anthropic"

    # Offline fallback still extracts models from providers.json + plugin-providers.json
    with patch("minisweagent.config.magpie.urllib.request.urlopen", side_effect=OSError("connection refused")):
        offline = discover_magpie(magpie_dir, probe_gateway=True)
    assert offline is not None
    assert offline.gateway_online is False
    ids = [m.id for m in offline.gateway_models]
    assert "zcode/GLM-5.3-Flash" in ids
    assert "deepseek/deepseek-flash" in ids


def test_zero_config_magpie_auto_resolve_and_no_plaintext_key_saved(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    magpie_dir = tmp_path / "magpie"
    _write_sample_magpie_dir(magpie_dir, addr="127.0.0.1:3499")
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.setenv("MAGPIE_CONFIG_DIR", str(magpie_dir))
    monkeypatch.delenv("MSWEA_MODEL_NAME", raising=False)

    with patch("minisweagent.config.magpie.urllib.request.urlopen", side_effect=OSError("offline")):
        assert has_configured_provider() is True
        resolved = get_active_provider()
        assert resolved is not None
        pid, pcfg = resolved
        assert pid == "magpie"
        assert pcfg.base_url == "http://127.0.0.1:3499/v1"
        assert pcfg.model == "opencode-go/deepseek-v4.1-flash"
        assert get_model_name() == "openai/opencode-go/deepseek-v4.1-flash"
        model = get_model(config={})
        assert model.config.model_name == "openai/opencode-go/deepseek-v4.1-flash"
        assert model.config.model_kwargs["api_base"] == "http://127.0.0.1:3499/v1"

        # Activating magpie:deepseek must NOT write Magpie's plaintext key into settings.json
        set_active_provider("magpie:deepseek", model="deepseek-v4-pro")
        saved = load_settings(settings_path)
        assert saved.active_provider == "magpie:deepseek"
        assert saved.providers["magpie:deepseek"].api_key == ""

        # Yet runtime resolution injects the live key from Magpie's providers.json
        _, live_ds = get_active_provider()
        built = build_model_config_from_provider("magpie:deepseek", live_ds)
        assert built["model_kwargs"]["api_key"] == "sk-magpie-ds-secret"
        assert built["model_kwargs"]["api_base"] == "https://api.deepseek.com/v1"

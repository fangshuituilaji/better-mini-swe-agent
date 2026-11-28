"""Cross-platform structured provider & model configuration (~/.better-mini-swe-agent/settings.json)."""

from __future__ import annotations

import copy
import json
import os
import re
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

ProtocolType = Literal["openai", "anthropic", "gemini", "openrouter", "litellm"]
EffortLevel = Literal["off", "low", "medium", "high", "max"]
VALID_EFFORT_LEVELS: tuple[EffortLevel, ...] = ("off", "low", "medium", "high", "max")

_ENV_VAR_RE = re.compile(r"^\$\{([A-Za-z_][A-Za-z0-9_]*)\}$")


def normalize_effort(raw: str | None) -> EffortLevel:
    """Normalize and validate thinking effort level (off | low | medium | high | max)."""
    val = (raw or "").strip().lower()
    if val in ("none", "disabled", "false"):
        return "off"
    if val in VALID_EFFORT_LEVELS:
        return val  # type: ignore[return-value]
    raise ValueError(f"Unsupported effort '{raw}'. Choose from: {', '.join(VALID_EFFORT_LEVELS)}")


class ProviderConfig(BaseModel):
    """Single model provider entry stored in settings.json."""

    model_config = ConfigDict(extra="allow")

    name: str
    protocol: ProtocolType = "openai"
    base_url: str = ""
    api_key: str = ""
    api_key_env: str = ""
    model: str = ""
    models: list[str] = Field(default_factory=list)
    context_window: int = 0
    model_context_windows: dict[str, int] = Field(default_factory=dict)
    reasoning_effort: EffortLevel = "high"
    extra_headers: dict[str, str] = Field(default_factory=dict)


class DeepSeekToolsConfig(BaseModel):
    """Configuration for DeepSeek native tools (web_search, web_fetch, ocr_file)."""

    model_config = ConfigDict(extra="allow")

    api_key: str = ""
    base_url: str = ""


class ToolsSettings(BaseModel):
    """Tool-specific API settings stored in settings.json."""

    model_config = ConfigDict(extra="allow")

    deepseek: DeepSeekToolsConfig = Field(default_factory=DeepSeekToolsConfig)


class SettingsFile(BaseModel):
    """Root schema for ~/.better-mini-swe-agent/settings.json."""

    model_config = ConfigDict(extra="allow")

    schema_version: int = 1
    active_provider: str = ""
    providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    tools: ToolsSettings = Field(default_factory=ToolsSettings)


BUILTIN_PROVIDER_PRESETS: dict[str, ProviderConfig] = {
    "deepseek": ProviderConfig(
        name="DeepSeek",
        protocol="openai",
        base_url="https://api.deepseek.com/v1",
        api_key_env="DEEPSEEK_API_KEY",
        model="deepseek-chat",
        models=["deepseek-chat", "deepseek-reasoner"],
        context_window=1_000_000,
    ),
    "openai": ProviderConfig(
        name="OpenAI",
        protocol="openai",
        base_url="",
        api_key_env="OPENAI_API_KEY",
        model="gpt-5.4",
        models=["gpt-5.4", "gpt-5.4-mini", "gpt-4o"],
    ),
    "anthropic": ProviderConfig(
        name="Anthropic",
        protocol="anthropic",
        base_url="",
        api_key_env="ANTHROPIC_API_KEY",
        model="claude-sonnet-4-5-20250929",
        models=["claude-opus-4-6-20260205", "claude-sonnet-4-5-20250929"],
    ),
    "gemini": ProviderConfig(
        name="Google Gemini",
        protocol="gemini",
        base_url="",
        api_key_env="GEMINI_API_KEY",
        model="gemini-2.5-pro",
        models=["gemini-2.5-pro", "gemini-2.5-flash"],
    ),
    "openrouter": ProviderConfig(
        name="OpenRouter",
        protocol="openrouter",
        base_url="",
        api_key_env="OPENROUTER_API_KEY",
        model="anthropic/claude-sonnet-4.5",
        models=["anthropic/claude-sonnet-4.5", "openai/gpt-5.4", "deepseek/deepseek-chat"],
    ),
    "kimi": ProviderConfig(
        name="Kimi (Moonshot)",
        protocol="openai",
        base_url="https://api.moonshot.cn/v1",
        api_key_env="MOONSHOT_API_KEY",
        model="kimi-k2-0905-preview",
        models=["kimi-k2-0905-preview", "moonshot-v1-128k"],
    ),
    "zhipu": ProviderConfig(
        name="智谱 GLM",
        protocol="openai",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        api_key_env="ZHIPUAI_API_KEY",
        model="glm-4.6",
        models=["glm-4.6", "glm-4.5"],
    ),
    "minimax": ProviderConfig(
        name="MiniMax",
        protocol="openai",
        base_url="https://api.minimax.chat/v1",
        api_key_env="MINIMAX_API_KEY",
        model="MiniMax-M1",
        models=["MiniMax-M1"],
    ),
    "magpie": ProviderConfig(
        name="Magpie 本地网关",
        protocol="openai",
        base_url="http://127.0.0.1:3425/v1",
        api_key="magpie",
        api_key_env="MAGPIE_API_KEY",
        model="auto",
        models=["auto", "claude-sonnet-4-5", "gpt-5.4", "deepseek-chat"],
    ),
    "cc-switch": ProviderConfig(
        name="CC Switch 本地代理",
        protocol="openai",
        base_url="http://127.0.0.1:15721/v1",
        api_key="cc-switch",
        api_key_env="CC_SWITCH_API_KEY",
        model="default",
        models=["default"],
    ),
    "ollama": ProviderConfig(
        name="Ollama 本地模型",
        protocol="openai",
        base_url="http://127.0.0.1:11434/v1",
        api_key="ollama",
        api_key_env="",
        model="qwen2.5-coder:32b",
        models=["qwen2.5-coder:32b", "deepseek-r1:14b"],
    ),
}


def get_settings_path() -> Path:
    """Return the cross-platform settings.json path."""
    override = os.getenv("BETTER_MINI_SETTINGS_PATH") or os.getenv("MSWEA_SETTINGS_PATH")
    if override:
        return Path(override).expanduser()
    return Path.home() / ".better-mini-swe-agent" / "settings.json"


def load_settings(path: Path | None = None) -> SettingsFile:
    """Load settings.json, returning an empty SettingsFile if absent."""
    target = path or get_settings_path()
    if not target.is_file():
        return SettingsFile()
    raw = json.loads(target.read_text(encoding="utf-8"))
    return SettingsFile.model_validate(raw)


def save_settings(settings: SettingsFile, path: Path | None = None) -> Path:
    """Atomically write settings.json while preserving extra metadata fields."""
    target = path or get_settings_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = target.with_suffix(".json.tmp")
    payload = json.dumps(settings.model_dump(mode="json"), indent=2, ensure_ascii=False) + "\n"
    tmp_path.write_text(payload, encoding="utf-8")
    os.replace(tmp_path, target)
    return target


def _discover_magpie_providers(*, probe_gateway: bool = True) -> dict[str, ProviderConfig]:
    from minisweagent.config.magpie import build_magpie_gateway_provider, discover_magpie

    discovery = discover_magpie(probe_gateway=probe_gateway)
    if discovery is None:
        return {}
    return {"magpie": build_magpie_gateway_provider(discovery), **discovery.direct_providers}


def _merge_magpie_live(saved_cfg: ProviderConfig, live_cfg: ProviderConfig) -> ProviderConfig:
    merged = saved_cfg.model_copy(deep=True)
    if not merged.base_url.strip():
        merged.base_url = live_cfg.base_url
    if not merged.api_key.strip():
        merged.api_key = live_cfg.api_key
    if not merged.api_key_env.strip():
        merged.api_key_env = live_cfg.api_key_env
    combined_models: list[str] = []
    for m in [merged.model, *merged.models, *live_cfg.models]:
        if m and m not in combined_models:
            combined_models.append(m)
    merged.models = combined_models
    merged.model_context_windows = {**live_cfg.model_context_windows, **merged.model_context_windows}
    if not merged.model and combined_models:
        merged.model = combined_models[0]
    if ctx := merged.model_context_windows.get(merged.model):
        merged.context_window = ctx
    elif not merged.context_window:
        merged.context_window = live_cfg.context_window
    return merged


def list_all_providers(
    settings: SettingsFile | None = None,
    *,
    probe_magpie: bool = True,
) -> dict[str, tuple[ProviderConfig, bool]]:
    """Return merged {provider_id: (ProviderConfig, is_saved_in_settings)}."""
    loaded = settings or load_settings()
    merged: dict[str, tuple[ProviderConfig, bool]] = {
        pid: (preset.model_copy(deep=True), False) for pid, preset in BUILTIN_PROVIDER_PRESETS.items()
    }
    magpie_map = _discover_magpie_providers(probe_gateway=probe_magpie)
    for pid, mcfg in magpie_map.items():
        merged[pid] = (mcfg.model_copy(deep=True), False)
    for pid, cfg in loaded.providers.items():
        if pid in magpie_map:
            merged[pid] = (_merge_magpie_live(cfg, magpie_map[pid]), True)
        else:
            merged[pid] = (cfg.model_copy(deep=True), True)
    return merged


def _expand_secret(raw: str) -> str:
    clean = raw.strip()
    if not clean:
        return ""
    if match := _ENV_VAR_RE.match(clean):
        return os.getenv(match.group(1), "").strip()
    return clean


def resolve_api_key(provider: ProviderConfig) -> str:
    """Resolve API key from literal value, ${ENV_VAR} reference, or api_key_env."""
    if expanded := _expand_secret(provider.api_key):
        return expanded
    if provider.api_key_env:
        return os.getenv(provider.api_key_env.strip(), "").strip()
    return ""


def get_deepseek_tools_config(settings_path: Path | None = None) -> DeepSeekToolsConfig:
    """Return the persisted tools.deepseek configuration."""
    return load_settings(settings_path).tools.deepseek


def set_deepseek_tools_config(
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    settings_path: Path | None = None,
) -> SettingsFile:
    """Update tools.deepseek settings and persist to settings.json."""
    settings = load_settings(settings_path)
    if api_key is not None:
        settings.tools.deepseek.api_key = api_key.strip()
    if base_url is not None:
        settings.tools.deepseek.base_url = base_url.strip().rstrip("/")
    save_settings(settings, settings_path)
    return settings


def resolve_deepseek_tools_api_key(settings_path: Path | None = None) -> tuple[str, str]:
    """Resolve DeepSeek Tools API key and its source.

    Priority: tools.deepseek.api_key -> DEEPSEEK_API_KEY env -> providers.deepseek.
    """
    settings = load_settings(settings_path)
    if key := _expand_secret(settings.tools.deepseek.api_key):
        return key, "tools.deepseek"
    if env_key := os.getenv("DEEPSEEK_API_KEY", "").strip():
        return env_key, "env:DEEPSEEK_API_KEY"
    if ds_provider := settings.providers.get("deepseek"):
        if p_key := resolve_api_key(ds_provider):
            return p_key, "providers.deepseek"
    return "", ""


def resolve_deepseek_tools_base_url(settings_path: Path | None = None) -> str:
    """Resolve DeepSeek Tools API base URL."""
    settings = load_settings(settings_path)
    if custom := settings.tools.deepseek.base_url.strip().rstrip("/"):
        return custom
    if env_url := os.getenv("DEEPSEEK_TOOLS_BASE_URL", "").strip().rstrip("/"):
        return env_url
    return "https://api.deepseek.com"


def format_litellm_model_name(provider: ProviderConfig, model_override: str | None = None) -> str:
    """Format model name for LiteLLM according to provider protocol and base_url."""
    raw = (model_override or provider.model).strip()
    if not raw or provider.protocol == "litellm":
        return raw
    if provider.protocol == "openai":
        if raw.startswith("openai/"):
            return raw
        if provider.base_url.strip() or "/" not in raw:
            return f"openai/{raw}"
        return raw
    prefix = f"{provider.protocol}/"
    return raw if raw.startswith(prefix) else f"{prefix}{raw}"


def build_model_config_from_provider(
    provider_id: str,
    provider: ProviderConfig,
    *,
    base_config: dict[str, Any] | None = None,
    model_override: str | None = None,
) -> dict[str, Any]:
    """Merge a ProviderConfig into a LitellmModel config dict."""
    cfg = copy.deepcopy(base_config) if base_config else {}
    cfg["provider_id"] = provider_id
    model_name = format_litellm_model_name(provider, model_override)
    if model_name:
        cfg["model_name"] = model_name

    model_kwargs = dict(cfg.get("model_kwargs") or {})
    if provider.base_url.strip():
        model_kwargs.setdefault("api_base", provider.base_url.strip())
    if resolved_key := resolve_api_key(provider):
        model_kwargs.setdefault("api_key", resolved_key)
    if provider.extra_headers:
        model_kwargs.setdefault("extra_headers", dict(provider.extra_headers))
    if model_kwargs:
        cfg["model_kwargs"] = model_kwargs

    if provider.base_url.strip() and "cost_tracking" not in cfg and "MSWEA_COST_TRACKING" not in os.environ:
        cfg["cost_tracking"] = "ignore_errors"
    selected_model = (model_override or provider.model).strip()
    ctx = provider.model_context_windows.get(selected_model) or provider.context_window
    if ctx > 0 and "context_window" not in cfg:
        cfg["context_window"] = ctx
    if "reasoning_effort" not in cfg:
        cfg["reasoning_effort"] = provider.reasoning_effort
    return cfg


def get_active_provider(
    settings_path: Path | None = None,
    provider_id: str | None = None,
    *,
    probe_magpie: bool = True,
) -> tuple[str, ProviderConfig] | None:
    """Look up the requested or active provider from settings.json, Magpie, and built-in presets."""
    settings = load_settings(settings_path)
    target_id = (provider_id or settings.active_provider).strip()
    magpie_map = _discover_magpie_providers(probe_gateway=probe_magpie)
    if not target_id:
        if "magpie" in magpie_map:
            return "magpie", magpie_map["magpie"].model_copy(deep=True)
        return None
    if target_id in settings.providers:
        cfg = settings.providers[target_id]
        if target_id in magpie_map:
            return target_id, _merge_magpie_live(cfg, magpie_map[target_id])
        return target_id, cfg.model_copy(deep=True)
    if target_id in magpie_map:
        return target_id, magpie_map[target_id].model_copy(deep=True)
    if target_id in BUILTIN_PROVIDER_PRESETS:
        return target_id, BUILTIN_PROVIDER_PRESETS[target_id].model_copy(deep=True)
    return None


def has_configured_provider(settings_path: Path | None = None) -> bool:
    """Return True if settings.json has an active/saved provider or Magpie config is discovered."""
    settings = load_settings(settings_path)
    if settings.active_provider.strip() or settings.providers:
        return True
    return bool(_discover_magpie_providers(probe_gateway=False))


def set_active_provider(
    provider_id: str,
    *,
    model: str | None = None,
    reasoning_effort: str | None = None,
    settings_path: Path | None = None,
) -> SettingsFile:
    """Activate a provider (materializing from Magpie or preset if needed) and save settings.json."""
    settings = load_settings(settings_path)
    if provider_id in settings.providers:
        cfg = settings.providers[provider_id]
    else:
        magpie_map = _discover_magpie_providers(probe_gateway=True)
        if provider_id in magpie_map:
            cfg = magpie_map[provider_id].model_copy(deep=True)
            # Never duplicate plaintext upstream API keys from Magpie's providers.json into settings.json.
            if provider_id.startswith("magpie:"):
                cfg.api_key = ""
            settings.providers[provider_id] = cfg
        elif provider_id in BUILTIN_PROVIDER_PRESETS:
            cfg = BUILTIN_PROVIDER_PRESETS[provider_id].model_copy(deep=True)
            settings.providers[provider_id] = cfg
        else:
            raise ValueError(f"Unknown provider '{provider_id}'.")

    if model is not None and model.strip():
        clean_model = model.strip()
        cfg.model = clean_model
        if clean_model not in cfg.models:
            cfg.models.insert(0, clean_model)
    if reasoning_effort is not None and reasoning_effort.strip():
        cfg.reasoning_effort = normalize_effort(reasoning_effort)
    if ctx := cfg.model_context_windows.get(cfg.model):
        cfg.context_window = ctx

    settings.active_provider = provider_id
    save_settings(settings, settings_path)
    return settings


def upsert_provider(
    provider_id: str,
    provider: ProviderConfig,
    *,
    activate: bool = False,
    settings_path: Path | None = None,
) -> SettingsFile:
    """Create or update a provider in settings.json."""
    clean_id = provider_id.strip()
    if not clean_id:
        raise ValueError("Provider ID cannot be empty.")
    settings = load_settings(settings_path)
    if provider.model and provider.model not in provider.models:
        provider.models = [provider.model, *provider.models]
    settings.providers[clean_id] = provider
    if activate or not settings.active_provider:
        settings.active_provider = clean_id
    save_settings(settings, settings_path)
    return settings


def remove_provider(provider_id: str, *, settings_path: Path | None = None) -> SettingsFile:
    """Remove a saved provider from settings.json."""
    settings = load_settings(settings_path)
    if provider_id not in settings.providers:
        raise ValueError(f"Provider '{provider_id}' is not saved in settings.json.")
    del settings.providers[provider_id]
    if settings.active_provider == provider_id:
        settings.active_provider = next(iter(settings.providers), "")
    save_settings(settings, settings_path)
    return settings

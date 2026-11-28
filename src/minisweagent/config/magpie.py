"""Cross-platform, read-only discovery of Magpie local gateway and provider configs."""

from __future__ import annotations

import json
import os
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field

from minisweagent.config.providers import ProtocolType, ProviderConfig

_DISABLE_VALUES = {"", "0", "false", "none", "off"}
_MAGPIE_MARKERS = ("providers.json", "gateway.json", "plugin-providers.json")


class MagpieModelInfo(BaseModel):
    """Single model entry exposed by Magpie gateway or fallback config."""

    id: str
    display_name: str = ""
    provider_id: str = ""
    context_window: int = 0


class MagpieDiscovery(BaseModel):
    """Snapshot of discovered Magpie configuration and optional live gateway state."""

    config_dir: str = ""
    gateway_addr: str = ""
    gateway_base_url: str = ""
    gateway_online: bool = False
    gateway_models: list[MagpieModelInfo] = Field(default_factory=list)
    direct_providers: dict[str, ProviderConfig] = Field(default_factory=dict)
    model_context_windows: dict[str, int] = Field(default_factory=dict)
    preferred_model: str = ""


def _read_json(path: Path) -> Any:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def find_magpie_config_dir(
    config_dir: Path | str | None = None,
    *,
    platform: str | None = None,
) -> Path | None:
    """Locate Magpie's config directory cross-platform without mutating it."""
    if config_dir is not None:
        p = Path(config_dir).expanduser()
        return p if p.is_dir() else None

    if "MAGPIE_CONFIG_DIR" in os.environ:
        raw = os.environ["MAGPIE_CONFIG_DIR"].strip()
        if raw.lower() in _DISABLE_VALUES:
            return None
        p = Path(raw).expanduser()
        return p if p.is_dir() else None

    # Keep tests hermetic so host ~/.config/magpie never leaks into unrelated unit tests
    # unless MAGPIE_CONFIG_DIR or explicit config_dir is provided.
    if "pytest" in sys.modules or os.getenv("MSWEA_SETTINGS_PATH") or os.getenv("BETTER_MINI_SETTINGS_PATH"):
        return None

    target = platform or sys.platform
    candidates: list[Path] = []
    if target.startswith("win"):
        if appdata := os.getenv("APPDATA"):
            candidates.append(Path(appdata) / "magpie")
        candidates.append(Path.home() / ".config" / "magpie")
        if local_appdata := os.getenv("LOCALAPPDATA"):
            candidates.append(Path(local_appdata) / "magpie")
    else:
        if xdg := os.getenv("XDG_CONFIG_HOME"):
            candidates.append(Path(xdg).expanduser() / "magpie")
        candidates.append(Path.home() / ".config" / "magpie")
        candidates.append(Path.home() / "Library" / "Application Support" / "magpie")

    for candidate in candidates:
        if candidate.is_dir() and any((candidate / marker).is_file() for marker in _MAGPIE_MARKERS):
            return candidate
    return None


def fetch_magpie_gateway_models(base_url: str, *, timeout: float = 0.8) -> list[MagpieModelInfo] | None:
    """Fetch live model list and context windows from Magpie's OpenAI-compatible /v1/models."""
    url = f"{base_url.rstrip('/')}/models"
    try:
        with urllib.request.urlopen(url, timeout=timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError, ValueError):
        return None

    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return None

    models: list[MagpieModelInfo] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        mid = str(row.get("id") or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        ctx_raw = row.get("context_window") or row.get("context_length") or row.get("max_input_tokens") or 0
        ctx = int(ctx_raw) if isinstance(ctx_raw, (int, float)) and ctx_raw > 0 else 0
        label = str(row.get("magpie_label") or row.get("display_name") or "").strip()
        owner = str(row.get("owned_by") or "").strip()
        models.append(MagpieModelInfo(id=mid, display_name=label, provider_id=owner, context_window=ctx))
    return models


def _dedup_models(items: list[Any]) -> list[str]:
    result: list[str] = []
    for item in items:
        s = str(item or "").strip()
        if s and s not in result:
            result.append(s)
    return result


def _pick_direct_endpoint(entry: dict[str, Any]) -> tuple[ProtocolType, str] | None:
    key_proto = str(entry.get("keyProtocol") or "").strip().lower()
    chat_url = str(entry.get("chat") or "").strip()
    anthropic_url = str(entry.get("anthropic") or "").strip()
    gemini_url = str(entry.get("gemini") or "").strip()

    if key_proto == "anthropic" and anthropic_url:
        return "anthropic", anthropic_url
    if key_proto == "gemini" and gemini_url:
        return "gemini", gemini_url
    if chat_url:
        return "openai", chat_url
    if anthropic_url:
        return "anthropic", anthropic_url
    if gemini_url:
        return "gemini", gemini_url
    return None


def _extract_preferred_model(applied_raw: Any) -> str:
    if not isinstance(applied_raw, dict):
        return ""
    for section in ("codex", "claude-desktop", "kimi", *applied_raw.keys()):
        block = applied_raw.get(section)
        if isinstance(block, dict):
            fields = block.get("fields")
            if isinstance(fields, dict):
                model = str(fields.get("model") or "").strip()
                if model:
                    return model
    return ""


def discover_magpie(
    config_dir: Path | str | None = None,
    *,
    probe_gateway: bool = True,
    gateway_timeout: float = 0.8,
    platform: str | None = None,
) -> MagpieDiscovery | None:
    """Discover Magpie gateway, direct providers, and models (strictly read-only)."""
    root = find_magpie_config_dir(config_dir, platform=platform)
    if root is None:
        return None

    gateway_raw = _read_json(root / "gateway.json")
    addr = str(gateway_raw.get("addr") or "").strip() if isinstance(gateway_raw, dict) else ""
    if not addr:
        addr = "127.0.0.1:3425"
    gateway_base_url = f"http://{addr}/v1"

    preferred_model = _extract_preferred_model(_read_json(root / "applied.json"))
    ctx_map: dict[str, int] = {}
    fallback_models: list[MagpieModelInfo] = []
    seen_fallback: set[str] = set()
    direct_providers: dict[str, ProviderConfig] = {}

    plugin_raw = _read_json(root / "plugin-providers.json")
    if isinstance(plugin_raw, list):
        for entry in plugin_raw:
            if not isinstance(entry, dict) or not entry.get("signedIn"):
                continue
            pid = str(entry.get("id") or "").strip()
            pname = str(entry.get("name") or pid).strip()
            for m in entry.get("models") or []:
                if not isinstance(m, dict):
                    continue
                mid = str(m.get("id") or "").strip()
                if not mid:
                    continue
                full_id = f"{pid}/{mid}" if pid else mid
                ctx = int(m["context"]) if isinstance(m.get("context"), (int, float)) and m["context"] > 0 else 0
                if ctx > 0:
                    ctx_map[full_id] = ctx
                    ctx_map.setdefault(mid, ctx)
                if full_id not in seen_fallback:
                    seen_fallback.add(full_id)
                    fallback_models.append(
                        MagpieModelInfo(
                            id=full_id,
                            display_name=f"{m.get('name') or mid} · {pname}",
                            provider_id=pid,
                            context_window=ctx,
                        )
                    )

    providers_raw = _read_json(root / "providers.json")
    if isinstance(providers_raw, dict):
        for entry in providers_raw.get("providers") or []:
            if not isinstance(entry, dict) or entry.get("hidden"):
                continue
            pid = str(entry.get("id") or "").strip()
            if not pid:
                continue
            pname = str(entry.get("name") or pid).strip()
            models = _dedup_models([*(entry.get("models") or []), *(entry.get("pickedFrom") or [])])
            for m in models:
                full_id = f"{pid}/{m}"
                if full_id not in seen_fallback:
                    seen_fallback.add(full_id)
                    fallback_models.append(
                        MagpieModelInfo(id=full_id, display_name=f"{m} · {pname}", provider_id=pid)
                    )

            api_key = str(entry.get("key") or "").strip()
            endpoint = _pick_direct_endpoint(entry)
            if api_key and endpoint is not None and models:
                proto, base_url = endpoint
                direct_ctx = {m: ctx_map[f"{pid}/{m}"] for m in models if f"{pid}/{m}" in ctx_map}
                direct_providers[f"magpie:{pid}"] = ProviderConfig(
                    name=f"{pname} (Magpie 直连)",
                    protocol=proto,
                    base_url=base_url,
                    api_key=api_key,
                    model=models[0],
                    models=models,
                    context_window=direct_ctx.get(models[0], 0),
                    model_context_windows=direct_ctx,
                )

    gateway_online = False
    gateway_models = fallback_models
    if probe_gateway:
        live = fetch_magpie_gateway_models(gateway_base_url, timeout=gateway_timeout)
        if live is not None:
            gateway_online = True
            if live:
                gateway_models = live
            for m in live:
                if m.context_window > 0:
                    ctx_map[m.id] = m.context_window

    return MagpieDiscovery(
        config_dir=str(root),
        gateway_addr=addr,
        gateway_base_url=gateway_base_url,
        gateway_online=gateway_online,
        gateway_models=gateway_models,
        direct_providers=direct_providers,
        model_context_windows=ctx_map,
        preferred_model=preferred_model,
    )


def build_magpie_gateway_provider(discovery: MagpieDiscovery) -> ProviderConfig:
    """Build a ProviderConfig representing Magpie's local OpenAI-compatible gateway."""
    models = [m.id for m in discovery.gateway_models]
    if discovery.preferred_model and discovery.preferred_model in models:
        default_model = discovery.preferred_model
    elif models:
        default_model = models[0]
    else:
        default_model = "auto"

    status = "在线" if discovery.gateway_online else "已发现"
    return ProviderConfig(
        name=f"Magpie 本地网关 ({status})",
        protocol="openai",
        base_url=discovery.gateway_base_url,
        api_key="magpie",
        api_key_env="MAGPIE_API_KEY",
        model=default_model,
        models=models or ["auto"],
        context_window=discovery.model_context_windows.get(default_model, 0),
        model_context_windows=dict(discovery.model_context_windows),
    )

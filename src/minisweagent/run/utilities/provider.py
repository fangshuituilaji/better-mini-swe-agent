#!/usr/bin/env python3
"""Manage model providers and custom endpoints in ~/.better-mini-swe-agent/settings.json."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from minisweagent.config.providers import (
    BUILTIN_PROVIDER_PRESETS,
    ProtocolType,
    ProviderConfig,
    get_active_provider,
    get_settings_path,
    list_all_providers,
    load_settings,
    remove_provider,
    resolve_api_key,
    set_active_provider,
    upsert_provider,
)

app = typer.Typer(
    help="Manage model providers, local gateways (Magpie/CC Switch/Ollama), and custom endpoints.",
    no_args_is_help=True,
    rich_markup_mode="rich",
    add_completion=False,
)
console = Console(highlight=False)

_VALID_PROTOCOLS = ("openai", "anthropic", "gemini", "openrouter", "litellm")


def _prompt(message: str, default: str = "") -> str:
    from prompt_toolkit.shortcuts.prompt import prompt as _pt_prompt

    return _pt_prompt(message, default=default)


def _key_status(pid: str, cfg: ProviderConfig) -> str:
    if pid.startswith("magpie:") and not cfg.api_key.strip():
        return "[cyan]Magpie 实时读取[/cyan]"
    if cfg.api_key.strip():
        return "[green]已配置[/green]"
    if resolve_api_key(cfg):
        return f"[cyan]环境变量 ({cfg.api_key_env})[/cyan]"
    if cfg.api_key_env:
        return f"[yellow]未配置 ({cfg.api_key_env})[/yellow]"
    return "[dim]无需[/dim]"


@app.command("list")
def list_providers() -> None:
    """List built-in presets, Magpie local/direct providers, and custom providers."""
    settings = load_settings()
    merged = list_all_providers(settings)
    table = Table(title=f"Providers ({get_settings_path()})")
    table.add_column("Active", justify="center", width=6)
    table.add_column("ID", style="bold cyan")
    table.add_column("Name")
    table.add_column("Protocol")
    table.add_column("Model")
    table.add_column("Effort")
    table.add_column("Base URL")
    table.add_column("Key")

    for pid, (cfg, saved) in merged.items():
        marker = "[bold green]●[/bold green]" if pid == settings.active_provider else ""
        if saved:
            source_tag = ""
        elif pid == "magpie" or pid.startswith("magpie:"):
            source_tag = " [cyan](Magpie)[/cyan]"
        else:
            source_tag = " [dim](预设)[/dim]"
        table.add_row(
            marker,
            pid,
            f"{cfg.name}{source_tag}",
            cfg.protocol,
            cfg.model or "-",
            cfg.reasoning_effort,
            cfg.base_url or "[dim]默认[/dim]",
            _key_status(pid, cfg),
        )
    console.print(table)


@app.command("use")
def use_provider(
    provider_id: str = typer.Argument(..., help="Provider ID to activate"),
    model: str | None = typer.Option(None, "-m", "--model", help="Optional default model override"),
    effort: str | None = typer.Option(None, "--effort", help="Thinking effort: off | low | medium | high | max"),
) -> None:
    """Activate a preset, Magpie, or saved provider as the default."""
    try:
        settings = set_active_provider(provider_id, model=model, reasoning_effort=effort)
    except ValueError as e:
        console.print(f"[bold red]{e}[/bold red]")
        raise typer.Exit(code=1) from e
    resolved = get_active_provider(provider_id=provider_id)
    cfg = resolved[1] if resolved else settings.providers[provider_id]
    console.print(
        f"已切换默认供应商: [bold green]{provider_id}[/bold green] ({cfg.name})"
        f" · 模型: [cyan]{cfg.model}[/cyan] · 思考: [magenta]{cfg.reasoning_effort}[/magenta]"
    )


@app.command("add")
def add_provider(
    provider_id: str | None = typer.Argument(None, help="Provider ID (e.g. deepseek, magpie, my-relay)"),
    name: str | None = typer.Option(None, "--name", help="Display name"),
    protocol: str | None = typer.Option(None, "--protocol", help="openai | anthropic | gemini | openrouter | litellm"),
    base_url: str | None = typer.Option(None, "--base-url", help="Custom API base URL"),
    api_key: str | None = typer.Option(None, "--api-key", help="API key or ${ENV_VAR}"),
    api_key_env: str | None = typer.Option(None, "--api-key-env", help="Fallback environment variable name"),
    model: str | None = typer.Option(None, "-m", "--model", help="Default model ID"),
    effort: str = typer.Option("high", "--effort", help="Thinking effort: off | low | medium | high | max"),
    use: bool = typer.Option(True, "--use/--no-use", help="Activate this provider immediately"),
) -> None:
    """Add or update a provider (interactive when options are omitted)."""
    pid = (provider_id or _prompt("Provider ID (e.g. deepseek, magpie, custom-1): ")).strip()
    if not pid:
        console.print("[bold red]Provider ID 不能为空[/bold red]")
        raise typer.Exit(code=1)

    settings = load_settings()
    base = settings.providers.get(pid) or BUILTIN_PROVIDER_PRESETS.get(pid) or ProviderConfig(name=pid)

    resolved_name = (name if name is not None else _prompt("显示名称: ", default=base.name)).strip() or pid
    raw_proto = (
        protocol
        if protocol is not None
        else _prompt("协议 (openai/anthropic/gemini/openrouter/litellm): ", default=base.protocol)
    ).strip()
    if raw_proto not in _VALID_PROTOCOLS:
        console.print(f"[bold red]不支持的协议 '{raw_proto}'，可选: {', '.join(_VALID_PROTOCOLS)}[/bold red]")
        raise typer.Exit(code=1)
    resolved_proto: ProtocolType = raw_proto  # type: ignore[assignment]

    resolved_url = (base_url if base_url is not None else _prompt("Base URL (官方默认可留空): ", default=base.base_url)).strip()
    resolved_key = (api_key if api_key is not None else _prompt("API Key (支持 ${ENV_VAR}，留空走环境变量): ", default=base.api_key)).strip()
    resolved_env = (api_key_env if api_key_env is not None else base.api_key_env).strip()
    resolved_model = (model if model is not None else _prompt("默认模型 ID: ", default=base.model)).strip()

    models = list(base.models)
    if resolved_model and resolved_model not in models:
        models.insert(0, resolved_model)

    from minisweagent.config.providers import normalize_effort

    try:
        resolved_effort = normalize_effort(effort)
    except ValueError as e:
        console.print(f"[bold red]{e}[/bold red]")
        raise typer.Exit(code=1) from e

    cfg = ProviderConfig(
        name=resolved_name,
        protocol=resolved_proto,
        base_url=resolved_url,
        api_key=resolved_key,
        api_key_env=resolved_env,
        model=resolved_model,
        models=models,
        reasoning_effort=resolved_effort,
        extra_headers=dict(base.extra_headers),
    )
    upsert_provider(pid, cfg, activate=use)
    console.print(
        f"已保存供应商 [bold green]{pid}[/bold green] ({cfg.name})"
        + (" 并设为默认" if use else "")
        + (f" · 模型: [cyan]{cfg.model}[/cyan]" if cfg.model else "")
    )


@app.command("remove")
def delete_provider(provider_id: str = typer.Argument(..., help="Saved provider ID to remove")) -> None:
    """Remove a saved provider from settings.json."""
    try:
        remove_provider(provider_id)
    except ValueError as e:
        console.print(f"[bold red]{e}[/bold red]")
        raise typer.Exit(code=1) from e
    console.print(f"已删除供应商: [bold yellow]{provider_id}[/bold yellow]")


@app.command("path")
def show_path() -> None:
    """Print the settings.json path."""
    typer.echo(str(get_settings_path()))


@app.command("magpie")
def show_magpie() -> None:
    """Inspect auto-discovered Magpie config, gateway status, and available models."""
    from minisweagent.config.magpie import discover_magpie

    discovery = discover_magpie(probe_gateway=True)
    if discovery is None:
        console.print("[yellow]未检测到本机 Magpie 配置目录（可通过 MAGPIE_CONFIG_DIR 指定）。[/yellow]")
        return

    status = "[bold green]在线[/bold green]" if discovery.gateway_online else "[yellow]离线（使用配置文件模型清单）[/yellow]"
    console.print(f"Magpie 配置目录: [cyan]{discovery.config_dir}[/cyan]")
    console.print(f"本地网关地址: [cyan]{discovery.gateway_base_url}[/cyan] · 状态: {status}")

    if discovery.gateway_models:
        table = Table(title="Magpie 网关模型 (provider: magpie)")
        table.add_column("Model ID", style="bold cyan")
        table.add_column("Display Name")
        table.add_column("Context Window", justify="right")
        for m in discovery.gateway_models:
            ctx = f"{m.context_window:,}" if m.context_window > 0 else "-"
            table.add_row(m.id, m.display_name or "-", ctx)
        console.print(table)

    if discovery.direct_providers:
        direct_table = Table(title="Magpie 直连供应商 (无需启动网关)")
        direct_table.add_column("Provider ID", style="bold green")
        direct_table.add_column("Protocol")
        direct_table.add_column("Base URL")
        direct_table.add_column("Default Model")
        for pid, cfg in discovery.direct_providers.items():
            direct_table.add_row(pid, cfg.protocol, cfg.base_url, cfg.model or "-")
        console.print(direct_table)

    console.print("切换示例: [dim]mini-extra provider use magpie -m <Model ID>[/dim]")


if __name__ == "__main__":
    app()

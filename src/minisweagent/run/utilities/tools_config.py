#!/usr/bin/env python3
"""Manage tool-specific API settings (DeepSeek Search / Fetch / OCR) in settings.json."""

from __future__ import annotations

import typer
from rich.console import Console
from rich.table import Table

from minisweagent.config.providers import (
    get_deepseek_tools_config,
    get_settings_path,
    resolve_deepseek_tools_api_key,
    resolve_deepseek_tools_base_url,
    set_deepseek_tools_config,
)

app = typer.Typer(
    help="Configure tool-specific APIs (DeepSeek Search / Fetch / OCR).",
    no_args_is_help=True,
    rich_markup_mode="rich",
    add_completion=False,
)
console = Console(highlight=False)

_SOURCE_LABELS = {
    "tools.deepseek": "[green]独立工具配置 (tools.deepseek)[/green]",
    "env:DEEPSEEK_API_KEY": "[cyan]环境变量 (DEEPSEEK_API_KEY)[/cyan]",
    "providers.deepseek": "[cyan]复用 deepseek 供应商 Key[/cyan]",
    "": "[yellow]未配置[/yellow]",
}


def _prompt(message: str, default: str = "") -> str:
    from prompt_toolkit.shortcuts.prompt import prompt as _pt_prompt

    return _pt_prompt(message, default=default)


@app.command("show")
def show_tools() -> None:
    """Show current DeepSeek Tools API status and configuration."""
    cfg = get_deepseek_tools_config()
    key, source = resolve_deepseek_tools_api_key()
    base_url = resolve_deepseek_tools_base_url()

    table = Table(title=f"Tools API ({get_settings_path()})")
    table.add_column("Tool Group", style="bold cyan")
    table.add_column("Covered Tools")
    table.add_column("Key Status")
    table.add_column("Base URL")
    table.add_row(
        "DeepSeek Tools",
        "web_search, web_fetch, ocr_file",
        _SOURCE_LABELS.get(source, source) if key else _SOURCE_LABELS[""],
        cfg.base_url or f"{base_url} [dim](默认)[/dim]",
    )
    console.print(table)


@app.command("set")
def set_tools(
    api_key: str | None = typer.Option(None, "--api-key", help="DeepSeek API key or ${ENV_VAR}"),
    base_url: str | None = typer.Option(None, "--base-url", help="DeepSeek Tools base URL"),
) -> None:
    """Configure DeepSeek Tools API key and base URL (interactive if flags omitted)."""
    current = get_deepseek_tools_config()
    resolved_key = (
        api_key
        if api_key is not None
        else _prompt("DeepSeek Tools API Key (支持 ${DEEPSEEK_API_KEY}，留空自动回退): ", default=current.api_key)
    )
    resolved_url = (
        base_url
        if base_url is not None
        else _prompt("Base URL (留空使用 https://api.deepseek.com): ", default=current.base_url)
    )
    set_deepseek_tools_config(api_key=resolved_key, base_url=resolved_url)
    key, source = resolve_deepseek_tools_api_key()
    status = _SOURCE_LABELS.get(source, source) if key else _SOURCE_LABELS[""]
    console.print(f"已更新 DeepSeek 工具 API 配置 · 当前状态: {status}")


@app.command("clear")
def clear_tools() -> None:
    """Clear dedicated DeepSeek Tools API settings from settings.json."""
    set_deepseek_tools_config(api_key="", base_url="")
    console.print("已清空独立 DeepSeek 工具 API 配置（仍会自动读取环境变量或 deepseek 供应商 Key）。")


if __name__ == "__main__":
    app()

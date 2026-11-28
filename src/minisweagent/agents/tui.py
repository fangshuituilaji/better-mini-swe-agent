"""Textual TUI agent providing a Claude Code-inspired interactive terminal UI."""

from __future__ import annotations

import asyncio
import atexit
import inspect
import os
import queue
import re
import shlex
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Literal, NoReturn

from rich.markup import escape

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.message import Message
from textual.screen import ModalScreen
from textual.widgets import Button, Collapsible, Input, Markdown, OptionList, Select, Static, TextArea
from textual.widgets._markdown import MarkdownStream
from textual.widgets.option_list import Option

from minisweagent.agents.compaction import compact_messages, format_context_usage, should_compact
from minisweagent.agents.default import AgentConfig, DefaultAgent
from minisweagent.exceptions import LimitsExceeded, Submitted, TimeExceeded, UserInterruption
from minisweagent.tools import SHELL_TOOL_NAMES, create_tool_registry
from minisweagent.utils.images import (
    AttachedImage,
    build_multimodal_content,
    build_user_message,
    extract_pasted_image_paths,
    load_image_file,
    looks_like_image_filename,
    read_clipboard_image,
)


@dataclass(frozen=True)
class UserTurn:
    """User submission carrying optional text and attached images."""

    text: str = ""
    images: tuple[AttachedImage, ...] = field(default_factory=tuple)

_tui_active = False


def _reset_terminal_modes() -> None:
    """Best-effort terminal mode reset if TUI exits abnormally."""
    global _tui_active
    if not _tui_active:
        return
    _tui_active = False
    out = sys.__stdout__
    if out is not None and getattr(out, "isatty", lambda: False)():
        try:
            out.write("\x1b[?1000l\x1b[?1002l\x1b[?1003l\x1b[?1006l\x1b[?25h\x1b[?1049l")
            out.flush()
        except Exception:
            pass


atexit.register(_reset_terminal_modes)


class TuiAgentConfig(AgentConfig):
    """Configuration for the Textual TUI agent."""

    mode: Literal["confirm", "yolo"] = "yolo"
    """Whether to ask for confirmation before running commands."""
    whitelist_actions: list[str] = []
    """Never confirm actions matching these regular expressions."""
    confirm_exit: bool = True
    """Keep waiting for follow-up turns after the agent finishes a task."""
    chat_mode: bool = True
    """Enabled by default for TUI chat sessions."""
    tools: list[str] = ["bash"]
    """Built-in tools enabled for this agent."""


def _is_completion_command(command: str) -> bool:
    """Return True if command is the standalone task-completion sentinel."""
    stripped = command.strip()
    lower = stripped.lower()
    for prefix in ("echo ", "write-output "):
        if lower.startswith(prefix):
            arg = stripped[len(prefix) :].strip().strip("'\"")
            return arg == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
    return False


def _extract_assistant_text(message: dict) -> str:
    """Extract only assistant prose text, excluding tool call payloads."""
    texts: list[str] = []
    content = message.get("content")
    if isinstance(content, str):
        if content.strip():
            texts.append(content.strip())
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict) and (text := item.get("text")):
                if isinstance(text, str) and text.strip():
                    texts.append(text.strip())
    if output := message.get("output"):
        if isinstance(output, list):
            for item in output:
                if isinstance(item, dict) and item.get("type") == "message":
                    for c in item.get("content", []):
                        if isinstance(c, dict) and (text := c.get("text")):
                            if isinstance(text, str) and text.strip():
                                texts.append(text.strip())
    return "\n\n".join(texts)


class ChatInput(TextArea):
    """Multi-line input box: Enter submits, Ctrl+J / Shift+Enter inserts newline, Ctrl+V / drag-drop attaches images."""

    class Submitted(Message):
        """Posted when the user presses Enter to submit."""

        def __init__(self, text: str) -> None:
            self.text = text
            super().__init__()

    class ImagePasted(Message):
        """Posted when an image is pasted from clipboard or dropped as a file path."""

        def __init__(self, images: list[AttachedImage]) -> None:
            self.images = images
            super().__init__()

    class ImagePasteFailed(Message):
        """Posted when Alt+V is pressed but no image is found on the clipboard."""

        def __init__(self, reason: str) -> None:
            self.reason = reason
            super().__init__()

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(
            soft_wrap=True,
            show_line_numbers=False,
            highlight_cursor_line=False,
            placeholder="输入消息，Alt+V/Ctrl+V/拖入图片，或 /provider、/models、/h ...",
            **kwargs,
        )

    async def _on_key(self, event: events.Key) -> None:
        if event.key == "alt+v":
            event.stop()
            event.prevent_default()
            if (img := read_clipboard_image()) is not None:
                self.post_message(self.ImagePasted([img]))
            else:
                self.post_message(
                    self.ImagePasteFailed("剪贴板中未检测到图片；可直接拖入图片路径或使用 /image <图片路径>。")
                )
            return
        if event.key == "ctrl+v":
            if (img := read_clipboard_image()) is not None:
                event.stop()
                event.prevent_default()
                self.post_message(self.ImagePasted([img]))
                return
        if event.key == "ctrl+c" and not self.selected_text:
            event.stop()
            event.prevent_default()
            self.app.action_interrupt_or_quit()
            return
        if event.key == "ctrl+d" and not self.text:
            event.stop()
            event.prevent_default()
            self.app.action_quit_app()
            return
        if event.key == "escape":
            event.stop()
            event.prevent_default()
            self.app.action_interrupt_busy()
            return
        if event.key == "enter":
            event.stop()
            event.prevent_default()
            self.post_message(self.Submitted(self.text))
            return
        if event.key in ("ctrl+j", "shift+enter"):
            event.stop()
            event.prevent_default()
            self.insert("\n")
            return
        await super()._on_key(event)

    async def _on_paste(self, event: events.Paste) -> None:
        if not event.text.strip():
            if (img := read_clipboard_image()) is not None:
                event.stop()
                event.prevent_default()
                self.post_message(self.ImagePasted([img]))
                return
        paths = extract_pasted_image_paths(event.text)
        if paths:
            loaded: list[AttachedImage] = []
            for p in paths:
                try:
                    loaded.append(load_image_file(p))
                except Exception:
                    continue
            if loaded:
                event.stop()
                event.prevent_default()
                self.post_message(self.ImagePasted(loaded))
                return
        if looks_like_image_filename(event.text):
            if (img := read_clipboard_image()) is not None:
                event.stop()
                event.prevent_default()
                self.post_message(self.ImagePasted([img]))
                return
        await super()._on_paste(event)


class ThinkingCard(Collapsible):
    """Collapsible card displaying the model's thinking/reasoning chain."""

    def __init__(self, **kwargs: Any) -> None:
        self._started_at = time.monotonic()
        self.thinking_text = ""
        self._body_widget = Static("", markup=False, classes="thinking-body")
        super().__init__(
            self._body_widget,
            title="💭 [bold #c4b5fd]思考中…[/]",
            collapsed=True,
            collapsed_symbol="▸",
            expanded_symbol="▾",
            classes="thinking-card thinking",
            **kwargs,
        )

    def set_text(self, text: str, *, finished: bool = False) -> None:
        self.thinking_text = text
        clean = text.strip()
        self._body_widget.update(clean or "(无思考内容)")
        dur = f"{time.monotonic() - self._started_at:.1f}s"
        n_chars = len(clean)
        if finished:
            self.remove_class("thinking")
            self.add_class("done")
            self.title = f"💭 [bold #a1a1aa]思考过程[/] [#71717a]· {dur} · {n_chars} 字[/]"
        else:
            self.title = f"💭 [bold #c4b5fd]思考中…[/] [#71717a]· {dur} · {n_chars} 字[/]"


class ToolCallCard(Collapsible):
    """Collapsible card displaying a tool call and its output with status color."""

    def __init__(
        self,
        command: str,
        *,
        tool_label: str = "Bash",
        tool_icon: str = "⚡",
        summary: str = "",
        input_preview: str | None = None,
        **kwargs: Any,
    ) -> None:
        self._started_at = time.monotonic()
        self.tool_label = tool_label
        self.tool_icon = tool_icon
        self.summary = summary
        self.command_text = command
        self.output_text = "(执行中...)"
        preview = input_preview if input_preview is not None else f"$ {command}"
        self._cmd_widget = Static(preview, markup=False, classes="tool-cmd")
        self._out_widget = Static(self.output_text, markup=False, classes="tool-out")
        super().__init__(
            self._cmd_widget,
            self._out_widget,
            title=self._format_title("[#fbbf24]●[/]", "[#71717a]执行中…[/]"),
            collapsed=True,
            collapsed_symbol="▸",
            expanded_symbol="▾",
            classes="tool-card running",
            **kwargs,
        )

    def _format_title(self, dot: str, status_markup: str) -> str:
        label = escape(self.tool_label)
        if self.summary:
            return (
                f"{dot} {self.tool_icon} [bold #e4e4e7]{label}[/] "
                f"[#a1a1aa]{escape(self.summary)}[/] [#71717a]·[/] {status_markup}"
            )
        return f"{dot} {self.tool_icon} [bold #e4e4e7]{label}[/] {status_markup}"

    def set_result(
        self,
        *,
        returncode: int | None,
        output: str,
        exception_info: str = "",
        submitted: bool = False,
        rejected: bool = False,
    ) -> None:
        """Update card status color, title, and output body."""
        self.remove_class("running", "success", "error")
        elapsed = time.monotonic() - self._started_at
        dur = f"{elapsed:.1f}s"
        clean_out = output.rstrip()
        n_lines = len(clean_out.splitlines()) if clean_out else 0
        parts = [p for p in (exception_info, clean_out) if p]
        body = "\n".join(parts) if parts else "(无输出)"
        self.output_text = body
        self._out_widget.update(body)

        if rejected:
            self.add_class("error")
            self.title = self._format_title("[#f87171]●[/]", "[#f87171]已拒绝[/]")
        elif submitted:
            self.add_class("success")
            self.title = self._format_title("[#4ade80]●[/]", f"[#71717a]完成 · {dur}[/]")
        elif returncode == 0:
            self.add_class("success")
            lines_info = f" · {n_lines} 行" if n_lines else ""
            self.title = self._format_title("[#4ade80]●[/]", f"[#71717a]成功 · {dur}{lines_info}[/]")
        else:
            self.add_class("error")
            suffix = f" (exit {returncode})" if returncode is not None else ""
            self.title = self._format_title("[#f87171]●[/]", f"[#f87171]失败{suffix}[/] [#71717a]· {dur}[/]")


class ChatScroll(VerticalScroll):
    """Scrollable chat log that notifies the app when the user scrolls away from bottom."""

    def watch_scroll_y(self, old_value: float, new_value: float) -> None:
        if hasattr(super(), "watch_scroll_y"):
            super().watch_scroll_y(old_value, new_value)
        if self.is_mounted and hasattr(self.app, "_on_chat_scroll_changed"):
            self.app._on_chat_scroll_changed()


class ProviderModal(ModalScreen[dict[str, Any] | None]):
    """Interactive modal for selecting, editing, or adding a model provider."""

    CSS = """
    ProviderModal {
        align: center middle;
        background: rgba(10, 10, 14, 0.78);
    }

    #provider-dialog {
        width: 92;
        max-width: 95%;
        height: 32;
        max-height: 92%;
        background: #181920;
        border: round #353644;
        padding: 1 2;
    }

    #provider-title {
        color: #f4f4f5;
        text-style: bold;
        margin-bottom: 1;
    }

    #provider-body {
        height: 1fr;
    }

    #provider-list {
        width: 34;
        height: 1fr;
        background: #121318;
        border: round #2b2e3b;
        margin-right: 2;
    }

    #provider-form {
        width: 1fr;
        height: 1fr;
        padding: 0 1;
    }

    .field-label {
        color: #a1a1aa;
        margin-top: 1;
    }

    .field-label:first-child {
        margin-top: 0;
    }

    #provider-form Input,
    #provider-form Select {
        margin-bottom: 0;
    }

    #prov-error {
        color: #f87171;
        margin-top: 1;
        height: auto;
    }

    #provider-actions {
        height: auto;
        align: right middle;
        margin-top: 1;
    }

    #provider-actions Button {
        margin-left: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "取消")]

    def __init__(self) -> None:
        super().__init__()
        from minisweagent.config.providers import list_all_providers, load_settings

        settings = load_settings()
        self._active_id = settings.active_provider
        self._providers = list_all_providers(settings)
        self._selected_id = self._active_id if self._active_id in self._providers else next(iter(self._providers), "__custom__")
        self._selected_api_key_env = ""
        self._syncing_model_select = False

    def compose(self) -> ComposeResult:
        options: list[Option] = []
        for pid, (cfg, saved) in self._providers.items():
            mark = "● " if pid == self._active_id else "  "
            if saved:
                tag = ""
            elif pid == "magpie" or pid.startswith("magpie:"):
                tag = " (Magpie)"
            else:
                tag = " (预设)"
            options.append(Option(f"{mark}{pid} · {cfg.name}{tag}", id=pid))
        options.append(Option("＋ 添加自定义供应商", id="__custom__"))

        with Vertical(id="provider-dialog"):
            yield Static("◆ 选择或自定义模型供应商", id="provider-title")
            with Horizontal(id="provider-body"):
                yield OptionList(*options, id="provider-list")
                with VerticalScroll(id="provider-form"):
                    yield Static("供应商 ID", classes="field-label")
                    yield Input(id="prov-id", placeholder="例如 my-relay")
                    yield Static("显示名称", classes="field-label")
                    yield Input(id="prov-name", placeholder="例如 我的中转站")
                    yield Static("协议类型", classes="field-label")
                    yield Select(
                        [
                            ("OpenAI 兼容", "openai"),
                            ("Anthropic", "anthropic"),
                            ("Google Gemini", "gemini"),
                            ("OpenRouter", "openrouter"),
                            ("LiteLLM 原生", "litellm"),
                        ],
                        value="openai",
                        allow_blank=False,
                        id="prov-protocol",
                    )
                    yield Static("Base URL（官方默认可留空）", classes="field-label")
                    yield Input(id="prov-base-url", placeholder="https://api.example.com/v1")
                    yield Static("API Key（支持 ${ENV_VAR}）", classes="field-label")
                    yield Input(id="prov-api-key", password=True, placeholder="sk-... 或 ${API_KEY}")
                    yield Static("快速选择可用模型（含 Magpie）", classes="field-label", id="prov-model-select-label")
                    yield Select([], allow_blank=True, id="prov-model-select")
                    yield Static("默认模型 ID", classes="field-label")
                    yield Input(id="prov-model", placeholder="例如 deepseek-chat")
                    yield Static("思考强度 (Effort)", classes="field-label")
                    yield Select(
                        [
                            ("high · 深度思考 (默认)", "high"),
                            ("max · 最大深度", "max"),
                            ("medium · 中等思考", "medium"),
                            ("low · 轻度思考", "low"),
                            ("off · 关闭思考", "off"),
                        ],
                        value="high",
                        allow_blank=False,
                        id="prov-effort",
                    )
                    yield Static("", id="prov-error")
            with Horizontal(id="provider-actions"):
                yield Button("工具 API 配置", id="provider-open-tools")
                yield Button("保存并切换", id="provider-apply", variant="success")
                yield Button("删除", id="provider-delete", variant="error")
                yield Button("取消 (Esc)", id="provider-cancel")

    def on_mount(self) -> None:
        option_list = self.query_one("#provider-list", OptionList)
        keys = [*self._providers.keys(), "__custom__"]
        idx = keys.index(self._selected_id) if self._selected_id in keys else 0
        option_list.highlighted = idx
        self._load_selection(self._selected_id)

    def _load_selection(self, pid: str) -> None:
        self._selected_id = pid
        id_input = self.query_one("#prov-id", Input)
        name_input = self.query_one("#prov-name", Input)
        proto_select = self.query_one("#prov-protocol", Select)
        url_input = self.query_one("#prov-base-url", Input)
        key_input = self.query_one("#prov-api-key", Input)
        model_select_label = self.query_one("#prov-model-select-label", Static)
        model_select = self.query_one("#prov-model-select", Select)
        model_input = self.query_one("#prov-model", Input)
        del_btn = self.query_one("#provider-delete", Button)
        self.query_one("#prov-error", Static).update("")

        if pid == "__custom__" or pid not in self._providers:
            self._selected_api_key_env = ""
            id_input.disabled = False
            id_input.value = ""
            name_input.value = ""
            proto_select.value = "openai"
            url_input.value = ""
            key_input.value = ""
            key_input.placeholder = "sk-... 或 ${API_KEY}"
            self._syncing_model_select = True
            try:
                model_select.set_options([])
                model_select.display = False
                model_select_label.display = False
            finally:
                self._syncing_model_select = False
            model_input.value = ""
            self.query_one("#prov-effort", Select).value = "high"
            del_btn.disabled = True
            return

        cfg, saved = self._providers[pid]
        self._selected_api_key_env = cfg.api_key_env
        id_input.disabled = True
        id_input.value = pid
        name_input.value = cfg.name
        proto_select.value = cfg.protocol
        url_input.value = cfg.base_url
        if pid.startswith("magpie:") and (not saved or not cfg.api_key):
            key_input.value = ""
            key_input.placeholder = "自动从 Magpie 配置实时读取（留空即可）"
        else:
            key_input.value = cfg.api_key
            key_input.placeholder = f"留空则读取 ${cfg.api_key_env}" if cfg.api_key_env else "sk-... 或 ${API_KEY}"
        self._syncing_model_select = True
        try:
            if cfg.models:
                opts = [
                    (f"{m} ({cfg.model_context_windows[m] // 1000}k)" if cfg.model_context_windows.get(m) else m, m)
                    for m in cfg.models
                ]
                model_select.set_options(opts)
                model_select.value = cfg.model if cfg.model in cfg.models else Select.BLANK
                model_select.display = True
                model_select_label.display = True
            else:
                model_select.set_options([])
                model_select.display = False
                model_select_label.display = False
        finally:
            self._syncing_model_select = False
        model_input.value = cfg.model
        self.query_one("#prov-effort", Select).value = getattr(cfg, "reasoning_effort", "high") or "high"
        del_btn.disabled = not saved

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._syncing_model_select or event.select.id != "prov-model-select":
            return
        if event.value is not Select.BLANK and isinstance(event.value, str):
            self.query_one("#prov-model", Input).value = event.value

    def on_option_list_option_highlighted(self, event: OptionList.OptionHighlighted) -> None:
        if event.option.id:
            self._load_selection(event.option.id)

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option.id:
            self._load_selection(event.option.id)

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "provider-open-tools":
            self.dismiss({"action": "open_tools"})
            return
        if event.button.id == "provider-cancel":
            self.dismiss(None)
            return
        if event.button.id == "provider-delete":
            if self._selected_id and self._selected_id != "__custom__":
                self.dismiss({"action": "delete", "id": self._selected_id})
            return
        if event.button.id == "provider-apply":
            pid = self.query_one("#prov-id", Input).value.strip()
            model = self.query_one("#prov-model", Input).value.strip()
            if not pid:
                self.query_one("#prov-error", Static).update("请填写供应商 ID")
                return
            if not model:
                self.query_one("#prov-error", Static).update("请填写默认模型 ID")
                return
            self.dismiss(
                {
                    "action": "apply",
                    "id": pid,
                    "name": self.query_one("#prov-name", Input).value.strip() or pid,
                    "protocol": str(self.query_one("#prov-protocol", Select).value or "openai"),
                    "base_url": self.query_one("#prov-base-url", Input).value.strip(),
                    "api_key": self.query_one("#prov-api-key", Input).value.strip(),
                    "api_key_env": self._selected_api_key_env,
                    "model": model,
                    "reasoning_effort": str(self.query_one("#prov-effort", Select).value or "high"),
                }
            )

    def action_cancel(self) -> None:
        self.dismiss(None)


class ToolsModal(ModalScreen[dict[str, Any] | None]):
    """Interactive modal for configuring DeepSeek Tools API (web_search, web_fetch, ocr_file)."""

    CSS = """
    ToolsModal {
        align: center middle;
        background: rgba(10, 10, 14, 0.78);
    }

    #tools-dialog {
        width: 78;
        max-width: 95%;
        height: auto;
        background: #181920;
        border: round #353644;
        padding: 1 2;
    }

    #tools-title {
        color: #f4f4f5;
        text-style: bold;
        margin-bottom: 1;
    }

    #tools-status {
        color: #7dd3fc;
        margin-bottom: 1;
        height: auto;
    }

    #tools-covered {
        color: #a1a1aa;
        margin-bottom: 1;
        height: auto;
    }

    .tools-label {
        color: #a1a1aa;
        margin-top: 1;
    }

    #tools-actions {
        height: auto;
        align: right middle;
        margin-top: 1;
    }

    #tools-actions Button {
        margin-left: 1;
    }
    """

    BINDINGS = [Binding("escape", "cancel", "取消")]

    _SOURCE_TEXT = {
        "tools.deepseek": "已配置（独立工具配置）",
        "env:DEEPSEEK_API_KEY": "已配置（环境变量 DEEPSEEK_API_KEY）",
        "providers.deepseek": "已配置（复用 deepseek 供应商 Key）",
        "": "未配置（联网搜索、网页抓取与 OCR 暂不可用）",
    }

    def compose(self) -> ComposeResult:
        from minisweagent.config.providers import (
            get_deepseek_tools_config,
            resolve_deepseek_tools_api_key,
            resolve_deepseek_tools_base_url,
        )

        cfg = get_deepseek_tools_config()
        key, source = resolve_deepseek_tools_api_key()
        status_text = self._SOURCE_TEXT.get(source, source) if key else self._SOURCE_TEXT[""]
        effective_url = resolve_deepseek_tools_base_url()

        with Vertical(id="tools-dialog"):
            yield Static("◆ 工具 API 配置（DeepSeek Search / Fetch / OCR）", id="tools-title")
            yield Static(f"当前状态：{status_text} · 生效地址：{effective_url}", id="tools-status")
            yield Static("覆盖工具：🔍 web_search · 🌐 web_fetch · 📑 ocr_file", id="tools-covered")
            yield Static("DeepSeek API Key（支持 ${DEEPSEEK_API_KEY}）", classes="tools-label")
            yield Input(
                value=cfg.api_key,
                password=True,
                placeholder="sk-... 或 ${DEEPSEEK_API_KEY}（留空则尝试环境变量/deepseek供应商）",
                id="tools-ds-key",
            )
            yield Static("Base URL（留空使用官方默认 https://api.deepseek.com）", classes="tools-label")
            yield Input(
                value=cfg.base_url,
                placeholder="https://api.deepseek.com",
                id="tools-ds-url",
            )
            with Horizontal(id="tools-actions"):
                yield Button("保存", id="tools-save", variant="success")
                yield Button("清空", id="tools-clear", variant="error")
                yield Button("取消 (Esc)", id="tools-cancel")

    def on_mount(self) -> None:
        self.query_one("#tools-ds-key", Input).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "tools-cancel":
            self.dismiss(None)
            return
        if event.button.id == "tools-clear":
            self.dismiss({"action": "clear"})
            return
        if event.button.id == "tools-save":
            self.dismiss(
                {
                    "action": "save",
                    "api_key": self.query_one("#tools-ds-key", Input).value.strip(),
                    "base_url": self.query_one("#tools-ds-url", Input).value.strip(),
                }
            )

    def action_cancel(self) -> None:
        self.dismiss(None)


class MiniTuiApp(App[None]):
    """Claude Code-inspired full-screen terminal UI for mini-swe-agent."""

    CSS = """
    Screen {
        layout: vertical;
        background: #141417;
        color: #e4e4e7;
        scrollbar-size: 1 1;
        scrollbar-color: #3f3f46;
        scrollbar-color-hover: #52525b;
        scrollbar-color-active: #71717a;
        scrollbar-background: #141417;
        scrollbar-background-hover: #141417;
        scrollbar-background-active: #141417;
    }

    #top-bar {
        dock: top;
        height: 1;
        background: #1a1a20;
        color: #a1a1aa;
        padding: 0 2;
    }

    #chat-scroll {
        height: 1fr;
        padding: 1 2;
        background: #141417;
        scrollbar-size: 1 1;
        scrollbar-color: #3f3f46;
        scrollbar-color-hover: #52525b;
        scrollbar-color-active: #71717a;
        scrollbar-background: #141417;
        scrollbar-background-hover: #141417;
        scrollbar-background-active: #141417;
    }

    .user-msg {
        background: #252530;
        border: round #353644;
        border-left: solid #d97757;
        padding: 0 2;
        margin: 0 0 1 0;
        color: #f3f4f6;
        text-style: bold;
    }

    .assistant-capsule {
        height: auto;
        background: #181c26;
        border: round #2b3448;
        border-left: solid #7dd3fc;
        padding: 0 1;
        margin: 0 0 1 0;
    }

    .assistant-header {
        color: #7dd3fc;
        text-style: bold;
        padding: 0 1;
        margin: 0;
    }

    .assistant-msg {
        margin: 0;
        padding: 0 1 0 3;
        background: transparent;
        color: #e5e7eb;
    }

    .assistant-msg > MarkdownBlock:last-child {
        margin-bottom: 0;
    }

    .system-note {
        color: #71717a;
        padding: 0 2;
        margin: 0 0 1 0;
    }

    .error-note {
        color: #f87171;
        padding: 0 2;
        margin: 0 0 1 0;
    }

    ToolCallCard,
    ThinkingCard {
        width: 1fr;
        height: auto;
        background: transparent;
        border: none;
        padding: 0;
        margin: 0 0 1 0;
    }

    ToolCallCard:focus-within,
    ThinkingCard:focus-within {
        background-tint: transparent;
    }

    ToolCallCard > CollapsibleTitle,
    ThinkingCard > CollapsibleTitle {
        width: 1fr;
        height: auto;
        padding: 0 1;
        background: transparent;
        color: #e4e4e7;
        text-style: none;
    }

    ToolCallCard > CollapsibleTitle:hover,
    ToolCallCard > CollapsibleTitle:focus,
    ThinkingCard > CollapsibleTitle:hover,
    ThinkingCard > CollapsibleTitle:focus {
        background: #1b1d25;
        color: #fafafa;
        text-style: none;
    }

    ToolCallCard > Contents,
    ThinkingCard > Contents {
        margin: 0 1 0 3;
        padding: 1 2;
        background: #171820;
        border-left: solid #3f3f46;
    }

    ThinkingCard.thinking > Contents {
        border-left: solid #a78bfa;
    }

    ThinkingCard.done > Contents {
        border-left: solid #52525b;
    }

    .thinking-body {
        color: #a1a1aa;
    }

    ToolCallCard.running > Contents {
        border-left: solid #fbbf24;
    }

    ToolCallCard.success > Contents {
        border-left: solid #4ade80;
    }

    ToolCallCard.error > Contents {
        border-left: solid #f87171;
    }

    .tool-cmd {
        color: #e5a97c;
        text-style: bold;
        margin-bottom: 1;
    }

    .tool-out {
        color: #a1a1aa;
    }

    ToolCallCard.error .tool-out {
        color: #fca5a5;
    }

    #status-line {
        color: #d97757;
        padding: 0 2;
        margin: 0 0 1 0;
        display: none;
    }

    #status-line.visible {
        display: block;
    }

    #confirm-bar {
        display: none;
        background: #1f1f26;
        border-top: solid #fbbf24;
        padding: 1 2;
        height: auto;
    }

    #confirm-bar.visible {
        display: block;
    }

    #confirm-cmd {
        color: #f4f4f5;
        margin-bottom: 1;
    }

    #confirm-actions {
        height: auto;
    }

    #confirm-actions Button {
        margin-right: 2;
    }

    #input-dock {
        dock: bottom;
        height: auto;
        padding: 0 2 1 2;
        background: #141417;
    }

    #image-bar {
        display: none;
        background: #1e1b2e;
        color: #c4b5fd;
        padding: 0 1;
        margin-bottom: 0;
        height: auto;
    }

    #image-bar.visible {
        display: block;
    }

    #input-box {
        height: auto;
        background: #1a1a20;
        border-top: solid #2e2e38;
        border-bottom: solid #2e2e38;
        padding: 0 1;
    }

    #input-box:focus-within {
        border-top: solid #d97757;
        border-bottom: solid #d97757;
    }

    #input-prompt {
        width: 2;
        height: 1;
        color: #d97757;
        text-style: bold;
        margin-top: 1;
    }

    #chat-input {
        width: 1fr;
        height: 3;
        border: none;
        background: transparent;
        color: #f4f4f5;
        padding: 1 0 0 0;
    }

    #chat-input:focus {
        border: none;
    }

    #bottom-meta {
        height: 1;
        padding: 0 1;
    }

    #hint-bar {
        width: 1fr;
        height: 1;
        color: #71717a;
    }

    #context-usage {
        width: auto;
        height: 1;
        color: #71717a;
    }

    #context-usage.warn {
        color: #fbbf24;
    }

    #context-usage.danger {
        color: #f87171;
        text-style: bold;
    }

    #jump-bar {
        display: none;
        height: auto;
        align: center middle;
        padding: 0 0 1 0;
    }

    #jump-bar.visible {
        display: block;
    }

    #jump-bottom {
        height: 1;
        min-width: 14;
        background: #272732;
        color: #e4e4e7;
        border: none;
        padding: 0 2;
    }

    #jump-bottom:hover {
        background: #353544;
        color: #ffffff;
    }

    #jump-bottom.has-new {
        background: #3b2620;
        color: #f4a285;
    }
    """

    BINDINGS = [
        Binding("ctrl+d", "quit_app", "退出", show=False),
        Binding("ctrl+c", "interrupt_or_quit", "中断/退出", show=False),
        Binding("escape", "interrupt_busy", "中断", show=False, priority=True),
    ]

    def __init__(
        self,
        agent: TuiAgent,
        initial_task: str = "",
        extra_kwargs: dict[str, Any] | None = None,
    ) -> None:
        super().__init__()
        self.agent = agent
        self.initial_task = initial_task
        self.extra_kwargs = extra_kwargs or {}
        self._busy = False
        self._awaiting_confirm = False
        self._auto_scroll = True
        self._has_unread_below = False
        self._worker_thread: threading.Thread | None = None
        self._md_streams: dict[int, MarkdownStream] = {}
        self._pending_images: list[AttachedImage] = []

    def compose(self) -> ComposeResult:
        yield Static(self._format_top_bar(), id="top-bar", markup=True)
        with ChatScroll(id="chat-scroll"):
            yield Static("", id="status-line")
        with Vertical(id="confirm-bar"):
            yield Static("", id="confirm-cmd", markup=False)
            with Horizontal(id="confirm-actions"):
                yield Button("执行 (Enter)", id="confirm-yes", variant="success")
                yield Button("拒绝 (Esc)", id="confirm-no", variant="error")
        with Vertical(id="input-dock"):
            with Horizontal(id="jump-bar"):
                yield Button("↓ 回到底部", id="jump-bottom", compact=True, flat=True)
            yield Static("", id="image-bar", markup=False)
            with Horizontal(id="input-box"):
                yield Static("❯", id="input-prompt")
                yield ChatInput(id="chat-input")
            with Horizontal(id="bottom-meta"):
                yield Static(
                    "Enter 发送 · Shift+Enter 换行 · Alt+V/Ctrl+V 贴图 · Esc 中断 · /provider · /tools · /effort · /exit",
                    id="hint-bar",
                    markup=False,
                )
                yield Static(self._format_context_bar()[0], id="context-usage", markup=False)

    def _format_top_bar(self) -> str:
        cfg = getattr(self.agent.model, "config", None)
        model_name = getattr(cfg, "model_name", "") or "model"
        provider_id = getattr(cfg, "provider_id", "") or ""
        model_display = f"{provider_id} / {model_name}" if provider_id else model_name
        cwd_path = Path.cwd()
        home_path = Path.home()
        try:
            rel = cwd_path.relative_to(home_path)
            cwd = "~" if str(rel) == "." else f"~/{rel.as_posix()}"
        except ValueError:
            cwd = str(cwd_path)
        mode = self.agent.config.mode
        mode_text = f"[#4ade80]{mode}[/]" if mode == "yolo" else f"[#fbbf24]{mode}[/]"
        effort = getattr(cfg, "reasoning_effort", "") or "high"
        effort_text = f"[#71717a]🧠 {effort}[/]" if effort == "off" else f"[#c4b5fd]🧠 {effort}[/]"
        return (
            f"[bold #d97757]◆ mini[/]  [#52525b]│[/]  [#a1a1aa]{escape(model_display)}[/]  "
            f"[#52525b]·[/]  {effort_text}  [#52525b]·[/]  [#71717a]{escape(cwd)}[/]  [#52525b]·[/]  {mode_text}  "
            f"[#52525b]·[/]  [#71717a]${self.agent.cost:.2f}[/]"
        )

    def _format_context_bar(self) -> tuple[str, float]:
        cfg = getattr(self.agent.model, "config", None)
        model_name = getattr(cfg, "model_name", "") or ""
        context_window = getattr(cfg, "context_window", 0) or 0
        if not context_window:
            from minisweagent.config.providers import get_active_provider

            if resolved := get_active_provider():
                context_window = resolved[1].context_window
        return format_context_usage(self.agent.messages, model_name=model_name, context_window=context_window)

    def refresh_context_usage(self) -> None:
        label, ratio = self._format_context_bar()
        widget = self.query_one("#context-usage", Static)
        widget.update(label)
        widget.remove_class("warn", "danger")
        if ratio >= 0.90:
            widget.add_class("danger")
        elif ratio >= 0.75:
            widget.add_class("warn")

    def refresh_top_bar(self) -> None:
        self.query_one("#top-bar", Static).update(self._format_top_bar())
        self.refresh_context_usage()

    def on_mount(self) -> None:
        global _tui_active
        _tui_active = True
        self.query_one("#chat-input", ChatInput).focus()
        self._worker_thread = threading.Thread(
            target=self.agent._run_loop,
            args=(self.initial_task,),
            kwargs=self.extra_kwargs,
            daemon=True,
        )
        self._worker_thread.start()
        if getattr(self.agent.model, "_unconfigured", False):
            self.add_system_note("欢迎使用 better-mini-swe-agent！首次使用请先选择或自定义一个模型供应商，保存后即可开始对话。")
            self.push_screen(ProviderModal(), self._on_provider_modal_result)

    def on_unmount(self) -> None:
        global _tui_active
        _tui_active = False
        self.agent._stop_event.set()
        self.agent._input_queue.put(None)
        self.agent._confirm_queue.put((False, "用户已退出"))

    def _is_near_bottom(self, scroll: ChatScroll | None = None) -> bool:
        scroll = scroll or self.query_one("#chat-scroll", ChatScroll)
        return scroll.max_scroll_y <= 0 or (scroll.max_scroll_y - scroll.scroll_y) <= 2

    def _update_jump_button(self) -> None:
        scroll = self.query_one("#chat-scroll", ChatScroll)
        jump_bar = self.query_one("#jump-bar", Horizontal)
        jump_btn = self.query_one("#jump-bottom", Button)
        if not self._auto_scroll and scroll.max_scroll_y > 0:
            jump_bar.add_class("visible")
        else:
            jump_bar.remove_class("visible")
        if self._has_unread_below:
            jump_btn.label = "↓ 有新输出 · 回到底部"
            jump_btn.add_class("has-new")
        else:
            jump_btn.label = "↓ 回到底部"
            jump_btn.remove_class("has-new")

    def _on_chat_scroll_changed(self) -> None:
        scroll = self.query_one("#chat-scroll", ChatScroll)
        if self._is_near_bottom(scroll):
            self._auto_scroll = True
            self._has_unread_below = False
        else:
            self._auto_scroll = False
        self._update_jump_button()

    def _scroll_to_bottom(self) -> None:
        self._auto_scroll = True
        self._has_unread_below = False
        self.query_one("#chat-scroll", ChatScroll).scroll_end(animate=False)
        self._update_jump_button()

    def _maybe_follow_bottom(self, was_following: bool, *, mark_unread: bool = True) -> None:
        if was_following:
            self.query_one("#chat-scroll", ChatScroll).scroll_end(animate=False)
        else:
            self._auto_scroll = False
            if mark_unread:
                self._has_unread_below = True
            self._update_jump_button()

    def _mount_before_status(self, widget: Any) -> None:
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)
        status = self.query_one("#status-line", Static)
        scroll.mount(widget, before=status)
        self._maybe_follow_bottom(was_following, mark_unread=True)

    def _refresh_image_bar(self) -> None:
        bar = self.query_one("#image-bar", Static)
        if not self._pending_images:
            bar.update("")
            bar.remove_class("visible")
            return
        chips = " · ".join(f"🖼️ {img.summary()}" for img in self._pending_images)
        bar.update(f"待发图片 ({len(self._pending_images)}): {chips}  [Enter 发送 · /clearimg 清空]")
        bar.add_class("visible")

    def _attach_images(self, images: list[AttachedImage]) -> None:
        if not images:
            return
        self._pending_images.extend(images)
        self._refresh_image_bar()
        self.query_one("#chat-input", ChatInput).focus()

    def _clear_pending_images(self) -> None:
        self._pending_images.clear()
        self._refresh_image_bar()

    def on_chat_input_image_pasted(self, event: ChatInput.ImagePasted) -> None:
        self._attach_images(event.images)

    def on_chat_input_image_paste_failed(self, event: ChatInput.ImagePasteFailed) -> None:
        self.add_system_note(event.reason)

    def add_user_message(self, text: str, images: list[AttachedImage] | None = None) -> None:
        parts: list[str] = []
        if text.strip():
            parts.append(escape(text))
        if images:
            chips = " ".join(f"[#c4b5fd]\\[🖼️ {escape(img.name)}][/]" for img in images)
            parts.append(chips)
        body = "\n".join(parts) or "[#c4b5fd]\\[🖼️ 图片][/]"
        self._mount_before_status(Static(f"[bold #d97757]❯[/] {body}", markup=True, classes="user-msg"))

    def add_assistant_message(self, text: str) -> None:
        capsule = Vertical(
            Static("◆ mini", markup=False, classes="assistant-header"),
            Markdown(text, classes="assistant-msg"),
            classes="assistant-capsule",
        )
        self._mount_before_status(capsule)

    def add_system_note(self, text: str, *, error: bool = False) -> None:
        cls = "error-note" if error else "system-note"
        self._mount_before_status(Static(text, markup=False, classes=cls))

    def add_tool_card(
        self,
        command: str,
        *,
        tool_label: str = "Bash",
        tool_icon: str = "⚡",
        summary: str = "",
        input_preview: str | None = None,
    ) -> ToolCallCard:
        card = ToolCallCard(
            command,
            tool_label=tool_label,
            tool_icon=tool_icon,
            summary=summary,
            input_preview=input_preview,
        )
        self._mount_before_status(card)
        return card

    def add_thinking_card(self) -> ThinkingCard:
        card = ThinkingCard()
        self._mount_before_status(card)
        return card

    def update_thinking_card(self, card: ThinkingCard, text: str, *, finished: bool = False) -> None:
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)
        card.set_text(text, finished=finished)
        self._maybe_follow_bottom(was_following, mark_unread=True)

    def start_assistant_stream(self) -> tuple[Vertical, Markdown]:
        header = Static("◆ mini", markup=False, classes="assistant-header")
        md = Markdown("", classes="assistant-msg")
        capsule = Vertical(header, md, classes="assistant-capsule")
        self._mount_before_status(capsule)
        self._md_streams[id(md)] = Markdown.get_stream(md)
        return capsule, md

    def append_assistant_stream(self, md: Markdown, delta: str) -> None:
        if not delta:
            return
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)
        stream = self._md_streams.get(id(md))
        if stream is not None:
            asyncio.create_task(stream.write(delta))
        else:
            asyncio.create_task(md.append(delta))
        self._maybe_follow_bottom(was_following, mark_unread=True)

    def finish_assistant_stream(self, md: Markdown, final_text: str = "") -> None:
        stream = self._md_streams.pop(id(md), None)
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)

        async def _finalize() -> None:
            if stream is not None:
                await stream.stop()
            elif final_text:
                await md.update(final_text)
            self._maybe_follow_bottom(was_following, mark_unread=True)

        asyncio.create_task(_finalize())

    def update_assistant_stream(self, md: Markdown, text: str) -> None:
        stream = self._md_streams.pop(id(md), None)
        if stream is not None:
            asyncio.create_task(stream.stop())
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)
        md.update(text)
        self._maybe_follow_bottom(was_following, mark_unread=True)

    def remove_widgets(self, *widgets: Any) -> None:
        for w in widgets:
            if w is not None:
                for child in getattr(w, "query", lambda *a: [])(Markdown):
                    if stream := self._md_streams.pop(id(child), None):
                        asyncio.create_task(stream.stop())
                w.remove()

    def remove_tool_card(self, card: ToolCallCard) -> None:
        card.remove()

    def update_tool_card(self, card: ToolCallCard, **kwargs: Any) -> None:
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)
        card.set_result(**kwargs)
        self._maybe_follow_bottom(was_following, mark_unread=True)

    def set_busy(self, busy: bool, label: str = "思考中...") -> None:
        scroll = self.query_one("#chat-scroll", ChatScroll)
        was_following = self._auto_scroll and self._is_near_bottom(scroll)
        self._busy = busy
        status = self.query_one("#status-line", Static)
        if busy:
            status.update(f"⏳ {label}")
            status.add_class("visible")
        else:
            status.remove_class("visible")
        self.refresh_top_bar()
        self._maybe_follow_bottom(was_following, mark_unread=False)

    def show_confirm(self, display: str) -> None:
        self._awaiting_confirm = True
        self.query_one("#confirm-cmd", Static).update(f"确认执行: {display}")
        self.query_one("#confirm-bar", Vertical).add_class("visible")
        self.query_one("#confirm-yes", Button).focus()

    def _resolve_confirm(self, approved: bool, reason: str = "") -> None:
        if not self._awaiting_confirm:
            return
        self._awaiting_confirm = False
        self.query_one("#confirm-bar", Vertical).remove_class("visible")
        self.agent._confirm_queue.put((approved, reason))
        self.query_one("#chat-input", ChatInput).focus()

    def on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "confirm-yes":
            self._resolve_confirm(True)
        elif event.button.id == "confirm-no":
            self._resolve_confirm(False, "用户拒绝执行该命令")
        elif event.button.id == "jump-bottom":
            self._scroll_to_bottom()
            self.query_one("#chat-input", ChatInput).focus()

    def on_key(self, event: events.Key) -> None:
        if self._awaiting_confirm:
            if event.key in ("enter", "y"):
                event.stop()
                event.prevent_default()
                self._resolve_confirm(True)
            elif event.key in ("escape", "n"):
                event.stop()
                event.prevent_default()
                self._resolve_confirm(False, "用户拒绝执行该命令")

    def on_chat_input_submitted(self, event: ChatInput.Submitted) -> None:
        text = event.text.strip()
        chat_input = self.query_one("#chat-input", ChatInput)
        if not text and not self._pending_images:
            return
        if text in {"/exit", "/quit"}:
            chat_input.clear()
            self.action_quit_app()
            return
        if text == "/y":
            chat_input.clear()
            self.agent.config.mode = "yolo"
            self.refresh_top_bar()
            self.add_system_note("已切换为 yolo 模式（自动执行命令）")
            if self._awaiting_confirm:
                self._resolve_confirm(True)
            return
        if text == "/c":
            chat_input.clear()
            self.agent.config.mode = "confirm"
            self.refresh_top_bar()
            self.add_system_note("已切换为 confirm 模式（执行前确认）")
            return
        if text == "/h":
            chat_input.clear()
            self.add_system_note(
                "可用命令：/provider (或 /p) 模型供应商 · /models 查看模型 · /model <名称> 切换模型 · /effort <档位> 思考强度 · Alt+V/Ctrl+V 或 /paste 粘贴剪贴板图片 · /image <路径> 附加图片 · /clearimg 清空待发图片 · /tools 工具API · /compact 压缩上下文 · /new 新会话 · /stop 停止(或 Esc) · /y 自动 · /c 确认 · /exit 退出"
            )
            return
        if text == "/paste":
            chat_input.clear()
            if (img := read_clipboard_image()) is not None:
                self._attach_images([img])
            else:
                self.add_system_note("剪贴板中未检测到图片；可直接拖入图片路径或使用 /image <图片路径>。")
            return
        if text == "/clearimg":
            chat_input.clear()
            self._clear_pending_images()
            self.add_system_note("已清空待发图片。")
            return
        if text.startswith("/image ") or text.startswith("/img "):
            chat_input.clear()
            rest = text.split(None, 1)[1].strip()
            try:
                tokens = shlex.split(rest, posix=(os.name != "nt"))
            except ValueError:
                tokens = [rest]
            if not tokens:
                self.add_system_note("用法: /image <图片路径> [附带提问]", error=True)
                return
            img_path = tokens[0]
            if (img_path.startswith('"') and img_path.endswith('"')) or (
                img_path.startswith("'") and img_path.endswith("'")
            ):
                img_path = img_path[1:-1]
            trailing_text = " ".join(tokens[1:]).strip()
            try:
                img = load_image_file(img_path)
            except Exception as e:
                self.add_system_note(f"加载图片失败: {e}", error=True)
                return
            if not trailing_text:
                self._attach_images([img])
                return
            self._pending_images.append(img)
            text = trailing_text
        if text == "/effort" or text.startswith("/effort "):
            chat_input.clear()
            arg = text.split(None, 1)[1].strip() if " " in text else ""
            if not arg:
                cur = getattr(getattr(self.agent.model, "config", None), "reasoning_effort", "high") or "high"
                self.add_system_note(f"当前思考强度: {cur}（可选: off / low / medium / high / max，输入 /effort <档位> 切换）")
                return
            try:
                level = self.agent.set_effort(arg)
                self.refresh_top_bar()
                self.add_system_note(f"已切换思考强度: {level}")
            except Exception as e:
                self.add_system_note(f"切换思考强度失败: {e}", error=True)
            return
        if text == "/models":
            chat_input.clear()
            from minisweagent.config.providers import get_active_provider

            resolved = get_active_provider()
            if resolved is None:
                self.add_system_note("当前未配置供应商，请先输入 /provider 选择或配置。")
                return
            pid, pcfg = resolved
            if not pcfg.models:
                self.add_system_note(f"当前供应商 {pid} ({pcfg.name}) 暂无预设模型列表，当前模型: {pcfg.model or '-'}")
                return
            lines = [f"当前供应商 {pid} ({pcfg.name}) 可用模型（输入 /model <ID> 切换）："]
            for m in pcfg.models:
                mark = "● " if m == pcfg.model else "  "
                ctx = pcfg.model_context_windows.get(m, 0)
                ctx_str = f" · {ctx // 1000}k" if ctx > 0 else ""
                lines.append(f"{mark}{m}{ctx_str}")
            self.add_system_note("\n".join(lines))
            return
        if text == "/stop":
            chat_input.clear()
            if self._busy:
                if self._awaiting_confirm:
                    self._resolve_confirm(False, "用户中断执行")
                self.agent.request_interrupt()
                self.set_busy(True, "正在中断...")
            else:
                self.add_system_note("当前没有正在执行的任务。")
            return
        if text == "/compact":
            chat_input.clear()
            if self._busy:
                self.add_system_note("Agent 正在处理中，请稍候再压缩上下文...")
                return
            summary = self.agent.compact_context()
            if summary:
                self.add_system_note("已手动压缩上下文历史，保留系统设定与近期对话。")
            else:
                self.add_system_note("当前对话较短，暂无需压缩。")
            return
        if text == "/new":
            chat_input.clear()
            if self._busy:
                self.add_system_note("Agent 正在处理中，请稍候再开启新会话...")
                return
            self._clear_pending_images()
            self.agent.reset_session()
            scroll = self.query_one("#chat-scroll", ChatScroll)
            for child in list(scroll.children):
                if child.id != "status-line":
                    child.remove()
            self.refresh_top_bar()
            self.add_system_note("已开启新会话。")
            return
        if text in {"/tools", "/tool"}:
            chat_input.clear()
            if self._busy:
                self.add_system_note("Agent 正在处理中，请稍候再配置工具 API...")
                return
            self.push_screen(ToolsModal(), self._on_tools_modal_result)
            return
        if text in {"/provider", "/p", "/model"}:
            chat_input.clear()
            if self._busy:
                self.add_system_note("Agent 正在处理中，请稍候再切换供应商...")
                return
            self.push_screen(ProviderModal(), self._on_provider_modal_result)
            return
        if text.startswith("/provider ") or text.startswith("/p "):
            chat_input.clear()
            if self._busy:
                self.add_system_note("Agent 正在处理中，请稍候再切换供应商...")
                return
            target_id = text.split(None, 1)[1].strip()
            try:
                summary = self.agent.switch_provider(target_id)
                self.refresh_top_bar()
                self.add_system_note(f"已切换供应商: {summary}")
            except Exception as e:
                self.add_system_note(f"切换供应商失败: {e}", error=True)
            return
        if text.startswith("/model "):
            chat_input.clear()
            if self._busy:
                self.add_system_note("Agent 正在处理中，请稍候再切换模型...")
                return
            target_model = text.split(None, 1)[1].strip()
            try:
                summary = self.agent.switch_model(target_model)
                self.refresh_top_bar()
                self.add_system_note(f"已切换模型: {summary}")
            except Exception as e:
                self.add_system_note(f"切换模型失败: {e}", error=True)
            return
        if self._busy:
            chat_input.clear()
            if self._awaiting_confirm:
                self._resolve_confirm(False, "用户插话转向")
            images = tuple(self._pending_images)
            self._clear_pending_images()
            self.add_user_message(text, images=list(images))
            self._scroll_to_bottom()
            steer_payload: str | UserTurn = UserTurn(text=text, images=images) if images else text
            self.agent.request_interrupt(steer_message=steer_payload)
            self.set_busy(True, "正在中断并转向...")
            return
        if getattr(self.agent.model, "_unconfigured", False):
            self.add_system_note("尚未配置模型供应商，请先在弹窗中选择或添加供应商。")
            self.push_screen(ProviderModal(), self._on_provider_modal_result)
            return

        chat_input.clear()
        images = tuple(self._pending_images)
        self._clear_pending_images()
        self.add_user_message(text, images=list(images))
        self._scroll_to_bottom()
        self.set_busy(True, "思考中...")
        self.agent._input_queue.put(UserTurn(text=text, images=images) if images else text)

    def _on_provider_modal_result(self, result: dict[str, Any] | None) -> None:
        self.query_one("#chat-input", ChatInput).focus()
        if not result:
            return
        action = result.get("action")
        if action == "open_tools":
            self.push_screen(ToolsModal(), self._on_tools_modal_result)
            return
        if action == "delete":
            from minisweagent.config.providers import remove_provider

            try:
                remove_provider(result["id"])
                self.add_system_note(f"已删除供应商: {result['id']}")
            except Exception as e:
                self.add_system_note(f"删除失败: {e}", error=True)
            return
        if action == "apply":
            from minisweagent.config.providers import ProviderConfig, upsert_provider

            try:
                cfg = ProviderConfig(
                    name=result["name"],
                    protocol=result["protocol"],
                    base_url=result["base_url"],
                    api_key=result["api_key"],
                    api_key_env=result.get("api_key_env", ""),
                    model=result["model"],
                    reasoning_effort=result.get("reasoning_effort", "high"),
                )
                upsert_provider(result["id"], cfg, activate=True)
                summary = self.agent.switch_provider(result["id"], model=result["model"])
                self.refresh_top_bar()
                self.add_system_note(f"已保存并切换供应商: {summary}")
            except Exception as e:
                self.add_system_note(f"切换供应商失败: {e}", error=True)

    def _on_tools_modal_result(self, result: dict[str, Any] | None) -> None:
        self.query_one("#chat-input", ChatInput).focus()
        if not result:
            return
        from minisweagent.config.providers import resolve_deepseek_tools_api_key, set_deepseek_tools_config

        action = result.get("action")
        if action == "clear":
            set_deepseek_tools_config(api_key="", base_url="")
            key, source = resolve_deepseek_tools_api_key()
            suffix = f"（当前回退来源：{source}）" if key else "（当前未配置 Key）"
            self.add_system_note(f"已清空独立 DeepSeek 工具 API 配置{suffix}")
            return
        if action == "save":
            set_deepseek_tools_config(
                api_key=result.get("api_key", ""),
                base_url=result.get("base_url", ""),
            )
            key, source = resolve_deepseek_tools_api_key()
            if key:
                self.add_system_note(f"已保存 DeepSeek 工具 API 配置（生效来源：{source}）")
            else:
                self.add_system_note("已更新 DeepSeek 工具 API 配置（当前未检测到有效 Key）")

    def action_quit_app(self) -> None:
        self.agent._stop_event.set()
        self.agent.request_interrupt()
        self.agent._input_queue.put(None)
        self.agent._confirm_queue.put((False, "用户已退出"))
        self.exit()

    def action_interrupt_busy(self) -> None:
        if len(self.screen_stack) > 1:
            self.pop_screen()
            return
        if self._awaiting_confirm:
            self._resolve_confirm(False, "用户中断执行")
            return
        if self._busy:
            self.agent.request_interrupt()
            self.set_busy(True, "正在中断...")

    def action_interrupt_or_quit(self) -> None:
        if self._awaiting_confirm:
            self._resolve_confirm(False, "用户中断执行")
            return
        if self._busy:
            self.agent.request_interrupt()
            self.set_busy(True, "正在中断...")
            return
        self.action_quit_app()


class LazyModel:
    """Defer heavy litellm import to a background thread so the TUI opens immediately."""

    def __init__(
        self,
        model_config: dict[str, Any],
        *,
        loader: Callable[[dict[str, Any]], Any] | None = None,
    ) -> None:
        from minisweagent.models import get_model_name

        self._unconfigured = False
        try:
            model_name = get_model_name(config=model_config)
        except ValueError:
            self._unconfigured = True
            model_name = "未配置 · 输入 /provider"
        provider_id = str(model_config.get("provider") or "")
        effort = str(model_config.get("reasoning_effort") or "")
        if (not provider_id or not effort) and not self._unconfigured:
            from minisweagent.config.providers import get_active_provider

            if resolved := get_active_provider():
                if not provider_id:
                    provider_id = resolved[0]
                if not effort:
                    effort = resolved[1].reasoning_effort
        self.config = SimpleNamespace(
            model_name=model_name,
            provider_id=provider_id,
            reasoning_effort=effort or "high",
        )
        self._model_config = model_config
        self._loader = loader
        self._model: Any = None
        self._error: BaseException | None = (
            ValueError("尚未配置模型供应商，请先使用 /provider 配置。") if self._unconfigured else None
        )
        self._ready = threading.Event()
        if self._unconfigured:
            self._ready.set()
        else:
            threading.Thread(target=self._load, daemon=True).start()

    def _load(self) -> None:
        try:
            if self._loader is not None:
                self._model = self._loader(self._model_config)
            else:
                import litellm

                litellm.suppress_debug_info = True
                from minisweagent.models import get_model

                self._model = get_model(config=self._model_config)
        except BaseException as e:
            self._error = e
        finally:
            self._ready.set()

    def resolve(self) -> Any:
        self._ready.wait()
        if self._error is not None:
            raise self._error
        return self._model

    def __getattr__(self, name: str) -> Any:
        return getattr(self.resolve(), name)


class TuiAgent(DefaultAgent):
    """DefaultAgent subclass driving a Textual TUI instead of plain stdout."""

    def __init__(
        self,
        *args: Any,
        config_class: type = TuiAgentConfig,
        model_factory: Callable[[dict[str, Any]], Any] | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(*args, config_class=config_class, **kwargs)
        self._app: MiniTuiApp | None = None
        self._input_queue: queue.Queue[str | UserTurn | None] = queue.Queue()
        self._confirm_queue: queue.Queue[tuple[bool, str]] = queue.Queue()
        self._empty_submit_retries = 0
        self._streamed_turn = False
        self._tool_registry = create_tool_registry(self.config.tools)
        self._model_factory = model_factory
        self._base_model_config: dict[str, Any] = dict(getattr(self.model, "_model_config", {}) or {})
        self._stop_event = threading.Event()
        self._interrupt_event = threading.Event()
        self._steer_lock = threading.Lock()
        self._steer_message: str | UserTurn | None = None
        self._pending_first_turn_images: list[AttachedImage] = []
        self._session_started = False

    @staticmethod
    def _unpack_turn(item: str | UserTurn) -> tuple[str, list[AttachedImage]]:
        if isinstance(item, UserTurn):
            return item.text, list(item.images)
        return item, []

    def request_interrupt(self, steer_message: str | UserTurn | None = None) -> None:
        with self._steer_lock:
            if steer_message is not None:
                self._steer_message = steer_message
            self._interrupt_event.set()

    def _resolve_interrupt(self) -> dict[str, Any]:
        with self._steer_lock:
            steer = self._steer_message
            self._steer_message = None
            self._interrupt_event.clear()
        if steer:
            s_text, s_imgs = self._unpack_turn(steer)
            prompt = f"[User interrupted and redirected]: {s_text}" if s_text else "[User interrupted and redirected with image]"
            return build_user_message(prompt, s_imgs, extra={"interrupt_type": "UserSteer", "steer_message": s_text})
        if self._app is not None:
            self._call_ui(self._app.add_system_note, "已中断当前操作，等待你的下一条指令。")
            self._call_ui(self._app.set_busy, False)
            with self._steer_lock:
                late_steer = self._steer_message
                if late_steer:
                    self._steer_message = None
                    self._interrupt_event.clear()
            if late_steer:
                self._call_ui(self._app.set_busy, True, "思考中...")
                s_text, s_imgs = self._unpack_turn(late_steer)
                prompt = f"[User interrupted and redirected]: {s_text}" if s_text else "[User interrupted and redirected with image]"
                return build_user_message(prompt, s_imgs, extra={"interrupt_type": "UserSteer", "steer_message": s_text})
            next_input = self._input_queue.get()
            if next_input is None or self._stop_event.is_set():
                raise Submitted(
                    {"role": "exit", "content": "", "extra": {"exit_status": "UserExit", "submission": ""}}
                )
            n_text, n_imgs = self._unpack_turn(next_input)
            return build_user_message(n_text, n_imgs, extra={"interrupt_type": "UserNewTask"})
        return {
            "role": "user",
            "content": "[Interrupted by user]",
            "extra": {"interrupt_type": "UserCancel"},
        }

    def _build_base_model_config(self) -> dict[str, Any]:
        if self._base_model_config:
            base = dict(self._base_model_config)
        else:
            cfg = getattr(self.model, "config", None)
            base = cfg.model_dump() if hasattr(cfg, "model_dump") else {}
        base.pop("model_name", None)
        base.pop("provider_id", None)
        base.pop("provider", None)
        base.pop("reasoning_effort", None)
        if isinstance(base.get("model_kwargs"), dict):
            mk = dict(base["model_kwargs"])
            mk.pop("api_base", None)
            mk.pop("api_key", None)
            mk.pop("extra_headers", None)
            base["model_kwargs"] = mk
        return base

    def _instantiate_model(self, model_cfg: dict[str, Any]) -> Any:
        if self._model_factory is not None:
            return self._model_factory(model_cfg)
        from minisweagent.models import get_model

        return get_model(config=model_cfg)

    def switch_provider(self, provider_id: str, *, model: str | None = None) -> str:
        """Persist active provider and hot-swap self.model for subsequent turns."""
        from minisweagent.config.providers import build_model_config_from_provider, get_active_provider, set_active_provider

        settings = set_active_provider(provider_id, model=model)
        resolved = get_active_provider(provider_id=provider_id)
        pcfg = resolved[1] if resolved else settings.providers[provider_id]
        new_cfg = build_model_config_from_provider(
            provider_id,
            pcfg,
            base_config=self._build_base_model_config(),
            model_override=model,
        )
        self.model = self._instantiate_model(new_cfg)
        return f"{provider_id} / {new_cfg.get('model_name', pcfg.model)}"

    def switch_model(self, model_name: str) -> str:
        """Hot-swap the current model (updating active provider if one is configured)."""
        from minisweagent.config.providers import get_active_provider

        if resolved := get_active_provider():
            return self.switch_provider(resolved[0], model=model_name)
        new_cfg = self._build_base_model_config()
        new_cfg["model_name"] = model_name
        self.model = self._instantiate_model(new_cfg)
        return model_name

    def set_effort(self, raw_effort: str) -> str:
        """Validate, apply, and persist thinking effort for the current session/provider."""
        from minisweagent.config.providers import get_active_provider, normalize_effort, set_active_provider

        effort = normalize_effort(raw_effort)
        if cfg := getattr(self.model, "config", None):
            cfg.reasoning_effort = effort
        if isinstance(self.model, LazyModel):
            self.model._model_config["reasoning_effort"] = effort
            if self.model._model is not None and (resolved_cfg := getattr(self.model._model, "config", None)):
                resolved_cfg.reasoning_effort = effort
        if resolved := get_active_provider():
            set_active_provider(resolved[0], reasoning_effort=effort)
        return effort

    def _call_ui(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        if self._app is None:
            return None
        return self._app.call_from_thread(fn, *args, **kwargs)

    def run(self, task: str = "", **kwargs: Any) -> dict:
        self._app = MiniTuiApp(agent=self, initial_task=task, extra_kwargs=kwargs)
        self._app.run()
        if self.messages:
            return self.messages[-1].get("extra", {})
        return {"exit_status": "UserExit", "submission": ""}

    def compact_context(self) -> str:
        """Compact older conversation history into a structured summary."""
        compacted, summary = compact_messages(self.messages, model=self.model)
        if summary:
            self.messages = compacted
        return summary

    def reset_session(self) -> None:
        """Reset in-memory session state so the next user message starts fresh."""
        self.messages = []
        self._session_started = False
        self._empty_submit_retries = 0
        self.n_calls = 0

    def _ensure_model_ready(self) -> None:
        if isinstance(self.model, LazyModel):
            if not self.model._ready.is_set():
                self._call_ui(self._app.set_busy, True, "加载模型中...")
            self.model = self.model.resolve()
            self._call_ui(self._app.refresh_top_bar)

    def _run_loop(self, initial_task: str = "", **kwargs: Any) -> None:
        pending_task: str | UserTurn = initial_task.strip()
        while not self._stop_event.is_set():
            if not pending_task:
                maybe_task = self._input_queue.get()
                if maybe_task is None or self._stop_event.is_set():
                    return
                pending_task = maybe_task
            try:
                self._ensure_model_ready()
                t_text, t_imgs = self._unpack_turn(pending_task)
                if not self._session_started:
                    self._session_started = True
                    self._pending_first_turn_images = t_imgs
                    super().run(t_text or ("请查看并分析这张图片。" if t_imgs else ""), **kwargs)
                else:
                    self.add_messages(build_user_message(t_text, t_imgs, extra={"interrupt_type": "UserNewTask"}))
                    while True:
                        try:
                            self.step()
                            self.n_consecutive_format_errors = 0
                        except UserInterruption as e:
                            self.add_messages(*e.messages)
                        except Submitted:
                            break
                        finally:
                            self.save(self.config.output_path)
                        if self.messages and self.messages[-1].get("role") == "exit":
                            break
                if self._app is not None and not self._stop_event.is_set():
                    self._call_ui(self._app.exit)
                return
            except Exception as e:
                pending_task = ""
                if self._stop_event.is_set():
                    return
                if self._app is not None:
                    try:
                        self._call_ui(
                            self._app.add_system_note,
                            f"运行出错: {e}（可继续输入、/compact 压缩上下文或 /new 开启新会话）",
                            error=True,
                        )
                        self._call_ui(self._app.set_busy, False)
                    except Exception:
                        return

    def _ensure_system_message(self) -> None:
        if not self.messages or self.messages[0].get("role") != "system":
            sys_msg = self.model.format_message(
                role="system",
                content=self._render_template(self.config.system_template),
            )
            self.messages.insert(0, sys_msg)

    def query(self) -> dict:
        self._ensure_system_message()
        cfg = getattr(self.model, "config", None)
        model_name = getattr(cfg, "model_name", "")
        context_window = getattr(cfg, "context_window", 0) or 0
        if should_compact(self.messages, model_name=model_name, context_window=context_window):
            if self.compact_context() and self._app is not None:
                self._call_ui(self._app.add_system_note, "上下文接近窗口上限，已自动压缩早期历史。")

        if self._interrupt_event.is_set():
            raise UserInterruption(self._resolve_interrupt())

        if self._app is None or not getattr(self.model, "supports_streaming", False):
            if self._app is not None:
                self._call_ui(self._app.set_busy, True, "思考中...")
            msg = super().query()
            if self._app is not None:
                self._call_ui(self._app.refresh_top_bar)
            return msg

        if 0 < self.config.step_limit <= self.n_calls or 0 < self.config.cost_limit <= self.cost:
            raise LimitsExceeded(
                {
                    "role": "exit",
                    "content": "LimitsExceeded",
                    "extra": {"exit_status": "LimitsExceeded", "submission": ""},
                }
            )
        if 0 < self.config.wall_time_limit_seconds <= int(time.time() - self._start_time):
            raise TimeExceeded(
                {
                    "role": "exit",
                    "content": "TimeExceeded",
                    "extra": {"exit_status": "TimeExceeded", "submission": ""},
                }
            )

        self.n_calls += 1
        self._call_ui(self._app.set_busy, True, "思考中...")

        thinking_card: ThinkingCard | None = None
        assistant_capsule: Vertical | None = None
        assistant_md: Markdown | None = None
        reasoning_buf: list[str] = []
        content_buf: list[str] = []
        pending_content: list[str] = []
        last_flush = 0.0

        def cleanup() -> None:
            nonlocal thinking_card, assistant_capsule, assistant_md
            self._call_ui(self._app.remove_widgets, thinking_card, assistant_capsule)
            thinking_card = None
            assistant_capsule = None
            assistant_md = None
            reasoning_buf.clear()
            content_buf.clear()
            pending_content.clear()

        def on_stream_event(kind: str, delta: str) -> None:
            nonlocal thinking_card, assistant_capsule, assistant_md, last_flush
            now = time.monotonic()
            if kind == "reset":
                cleanup()
                return
            if kind == "reasoning":
                reasoning_buf.append(delta)
                if thinking_card is None:
                    thinking_card = self._call_ui(self._app.add_thinking_card)
                    last_flush = 0.0
                if now - last_flush >= 0.08:
                    self._call_ui(
                        self._app.update_thinking_card,
                        thinking_card,
                        "".join(reasoning_buf),
                        finished=False,
                    )
                    last_flush = now
            elif kind == "content":
                if thinking_card is not None and not content_buf:
                    self._call_ui(
                        self._app.update_thinking_card,
                        thinking_card,
                        "".join(reasoning_buf),
                        finished=True,
                    )
                content_buf.append(delta)
                pending_content.append(delta)
                if assistant_md is None:
                    assistant_capsule, assistant_md = self._call_ui(self._app.start_assistant_stream)
                    last_flush = 0.0
                if now - last_flush >= 0.08:
                    chunk_text = "".join(pending_content)
                    pending_content.clear()
                    self._call_ui(self._app.append_assistant_stream, assistant_md, chunk_text)
                    last_flush = now

        query_sig = inspect.signature(self.model.query)
        accepts_cancel = "cancel_event" in query_sig.parameters or any(
            p.kind == inspect.Parameter.VAR_KEYWORD for p in query_sig.parameters.values()
        )
        query_kwargs: dict[str, Any] = {"on_stream_event": on_stream_event}
        if accepts_cancel:
            query_kwargs["cancel_event"] = self._interrupt_event

        try:
            message = self.model.query(self.messages, **query_kwargs)
        except UserInterruption:
            cleanup()
            raise UserInterruption(self._resolve_interrupt())
        except Exception as e:
            cleanup()
            if "context" in str(e).lower() and ("exceed" in str(e).lower() or "length" in str(e).lower()):
                if self.compact_context():
                    if self._app is not None:
                        self._call_ui(self._app.add_system_note, "检测到上下文超限，已自动压缩历史并重试...")
                    try:
                        message = self.model.query(self.messages, **query_kwargs)
                    except UserInterruption:
                        cleanup()
                        raise UserInterruption(self._resolve_interrupt())
                else:
                    raise
            else:
                raise
        if self._interrupt_event.is_set():
            cleanup()
            raise UserInterruption(self._resolve_interrupt())

        if thinking_card is not None:
            final_rc = message.get("reasoning_content") or "".join(reasoning_buf)
            self._call_ui(self._app.update_thinking_card, thinking_card, final_rc, finished=True)
        if pending_content and assistant_md is not None:
            self._call_ui(self._app.append_assistant_stream, assistant_md, "".join(pending_content))
            pending_content.clear()
        final_text = _extract_assistant_text(message) or "".join(content_buf).strip()
        if assistant_md is not None and final_text:
            self._call_ui(self._app.finish_assistant_stream, assistant_md, final_text)
        elif assistant_md is not None and not final_text:
            self._call_ui(self._app.remove_widgets, assistant_capsule)
            assistant_capsule = None
            assistant_md = None
        elif assistant_md is None and final_text:
            self._call_ui(self._app.add_assistant_message, final_text)
            self._streamed_turn = True

        self._streamed_turn = self._streamed_turn or thinking_card is not None or assistant_md is not None
        self.cost += message.get("extra", {}).get("cost", 0.0)
        self.add_messages(message)
        self._call_ui(self._app.refresh_top_bar)
        return message

    def add_messages(self, *messages: dict) -> list[dict]:
        for msg in messages:
            if (
                self._pending_first_turn_images
                and msg.get("role") == "user"
                and isinstance(msg.get("content"), str)
            ):
                imgs = self._pending_first_turn_images
                self._pending_first_turn_images = []
                msg["content"] = build_multimodal_content(msg["content"], imgs)
                msg.setdefault("extra", {})["images"] = [
                    {"name": i.name, "mime_type": i.mime_type, "size_bytes": i.size_bytes} for i in imgs
                ]
            if msg.get("role") == "assistant" and self._app is not None:
                if self._streamed_turn:
                    self._streamed_turn = False
                    continue
                if rc := msg.get("reasoning_content"):
                    if isinstance(rc, str) and rc.strip():
                        card = self._call_ui(self._app.add_thinking_card)
                        self._call_ui(self._app.update_thinking_card, card, rc, finished=True)
                if text := _extract_assistant_text(msg):
                    self._call_ui(self._app.add_assistant_message, text)
        return super().add_messages(*messages)

    def _should_ask_confirmation(self, action: dict[str, Any]) -> bool:
        tool_name = action.get("tool_name") or "bash"
        cmd = action.get("command", "")
        if tool_name in SHELL_TOOL_NAMES and _is_completion_command(cmd):
            return False
        spec = self._tool_registry.get(tool_name)
        if spec and spec.read_only:
            return False
        return self.config.mode == "confirm" and not any(re.match(r, cmd) for r in self.config.whitelist_actions)

    def execute_actions(self, message: dict) -> list[dict]:
        actions = message.get("extra", {}).get("actions", [])
        outputs: list[dict] = []
        last_card: ToolCallCard | None = None
        interrupted_cancel = False
        observations_added = False
        try:
            for action in actions:
                if self._interrupt_event.is_set():
                    outputs.append(
                        {
                            "output": "[Command interrupted by user]",
                            "returncode": -1,
                            "exception_info": "Interrupted by user",
                        }
                    )
                    interrupted_cancel = True
                    break
                tool_name = action.get("tool_name") or "bash"
                cmd = action.get("command", "")
                args = action.get("args") if isinstance(action.get("args"), dict) else {"command": cmd}
                spec = self._tool_registry.get(tool_name)
                if tool_name in SHELL_TOOL_NAMES and _is_completion_command(cmd):
                    last_card = None
                else:
                    label = spec.display_label() if spec else tool_name
                    icon = spec.icon if spec else "⚙"
                    summary = spec.summary_text(args) if spec else ""
                    preview = spec.input_text(args) if spec else str(args)
                    last_card = self._call_ui(
                        self._app.add_tool_card,
                        cmd or preview,
                        tool_label=label,
                        tool_icon=icon,
                        summary=summary,
                        input_preview=preview,
                    )
                if self._should_ask_confirmation(action):
                    confirm_text = spec.input_text(args) if spec else cmd
                    self._call_ui(self._app.show_confirm, confirm_text)
                    approved, reason = self._confirm_queue.get()
                    if not approved:
                        if last_card is not None:
                            self._call_ui(
                                self._app.update_tool_card,
                                last_card,
                                returncode=-1,
                                output=reason or "用户拒绝执行该命令",
                                rejected=True,
                            )
                        raise UserInterruption(
                            {
                                "role": "user",
                                "content": f"Commands not executed. {reason or 'The user rejected your commands.'}",
                                "extra": {"interrupt_type": "UserRejection"},
                            }
                        )
                self._call_ui(
                    self._app.set_busy,
                    True,
                    "执行命令中..." if tool_name in SHELL_TOOL_NAMES else "执行中...",
                )
                try:
                    out = self._tool_registry.execute(action, env=self.env, cancel_event=self._interrupt_event)
                except UserInterruption as ue:
                    if ue.messages and ue.messages[0].get("extra", {}).get("interrupt_type") == "UserCancel":
                        out = {
                            "output": "[Command interrupted by user]",
                            "returncode": -1,
                            "exception_info": "Interrupted by user",
                        }
                        outputs.append(out)
                        if last_card is not None:
                            self._call_ui(
                                self._app.update_tool_card,
                                last_card,
                                returncode=-1,
                                output=out["output"],
                                exception_info=out["exception_info"],
                            )
                        interrupted_cancel = True
                        break
                    raise
                outputs.append(out)
                if last_card is not None:
                    self._call_ui(
                        self._app.update_tool_card,
                        last_card,
                        returncode=out.get("returncode"),
                        output=out.get("output", ""),
                        exception_info=out.get("exception_info", ""),
                    )
        except Submitted as e:
            submission = e.messages[0].get("content", "")
            outputs.append(
                {
                    "output": submission or "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
                    "returncode": 0,
                    "exception_info": "",
                }
            )
            assistant_text = _extract_assistant_text(message)
            if not assistant_text and not submission.strip() and self._empty_submit_retries < 2:
                self._empty_submit_retries += 1
                if last_card is not None:
                    self._call_ui(self._app.remove_tool_card, last_card)
                submit_cmd = (
                    "Write-Output COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
                    if self._tool_registry.get("powershell") is not None
                    else "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"
                )
                raise UserInterruption(
                    {
                        "role": "user",
                        "content": (
                            f"你刚才在正文为空的情况下调用了结束命令 `{submit_cmd}`，导致用户没有看到任何回答。"
                            "请注意：执行结束命令后会立刻终止本轮并交还控制权，之后不会再有下一轮让你补写正文！"
                            "请立即在本次回复的正文（content）中直接写出完整、可独立阅读的最终答复"
                            "（不要只写“接下来我会说明……”之类的预告句，也不要只写在思考过程里），"
                            f"并在同一条回复中再次调用结束命令 `{submit_cmd}`。"
                        ),
                        "extra": {"interrupt_type": "EmptySubmissionRetry"},
                    }
                )
            self._empty_submit_retries = 0
            if not assistant_text and submission.strip():
                self._call_ui(self._app.add_assistant_message, submission.strip())
            if last_card is not None:
                self._call_ui(self._app.remove_tool_card, last_card)
            super().add_messages(
                *self.model.format_observation_messages(message, outputs, self.get_template_vars())
            )
            observations_added = True
            self._wait_for_next_turn_or_submit(e)
        finally:
            if observations_added:
                result = []
            else:
                result = super().add_messages(
                    *self.model.format_observation_messages(message, outputs, self.get_template_vars())
                )
            if not interrupted_cancel:
                tool_images: list[AttachedImage] = []
                for out in outputs:
                    extra = out.get("extra") if isinstance(out, dict) else None
                    if isinstance(extra, dict) and isinstance(extra.get("attached_images"), list):
                        tool_images.extend(extra["attached_images"])
                if tool_images:
                    super().add_messages(
                        build_user_message(
                            "以上工具已读取图片文件，请结合图片内容继续回答：",
                            tool_images,
                            extra={"tool_images": True},
                        )
                    )
        if interrupted_cancel:
            raise UserInterruption(self._resolve_interrupt())
        return result

    def _wait_for_next_turn_or_submit(self, e: Submitted) -> NoReturn:
        if self.config.confirm_exit:
            self._call_ui(self._app.set_busy, False)
            next_input = self._input_queue.get()
            if next_input is not None:
                n_text, n_imgs = self._unpack_turn(next_input)
                raise UserInterruption(
                    build_user_message(n_text, n_imgs, extra={"interrupt_type": "UserNewTask"})
                )
        raise e

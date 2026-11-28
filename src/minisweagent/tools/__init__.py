"""Tool registry and built-in complementary tool definitions."""

from __future__ import annotations

import inspect
import os
import sys
import threading
from collections.abc import Callable
from typing import Any

from minisweagent.models.utils.actions_toolcall import BASH_TOOL
from minisweagent.tools.base import ToolSpec
from minisweagent.tools.deepseek_tools import OCR_FILE_SPEC, WEB_FETCH_SPEC, WEB_SEARCH_SPEC
from minisweagent.tools.files import (
    EDIT_FILE_SPEC,
    GREP_FILES_SPEC,
    LIST_DIR_SPEC,
    READ_FILE_SPEC,
    WRITE_FILE_SPEC,
)
from minisweagent.tools.windows_bash import WINDOWS_BASH_TOOL_SPEC


def _bash_placeholder(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    raise RuntimeError("bash tool must be executed via Environment.execute()")


BASH_TOOL_SPEC = ToolSpec(
    name="bash",
    label="Bash",
    icon="⚡",
    read_only=False,
    schema=BASH_TOOL,
    handler=_bash_placeholder,
    format_input=lambda args: f"$ [{args['cwd']}] {args.get('command', '')}"
    if args.get("cwd")
    else f"$ {args.get('command', '')}",
)

BUILTIN_TOOLS: dict[str, ToolSpec] = {
    "bash": BASH_TOOL_SPEC,
    "read_file": READ_FILE_SPEC,
    "edit_file": EDIT_FILE_SPEC,
    "write_file": WRITE_FILE_SPEC,
    "list_dir": LIST_DIR_SPEC,
    "grep_files": GREP_FILES_SPEC,
    "web_search": WEB_SEARCH_SPEC,
    "web_fetch": WEB_FETCH_SPEC,
    "ocr_file": OCR_FILE_SPEC,
}

SHELL_TOOL_NAMES: frozenset[str] = frozenset({"bash", "powershell"})


def get_platform_bash_spec(platform: str | None = None) -> ToolSpec:
    """Return the platform-isolated bash ToolSpec (Windows vs POSIX)."""
    target = platform or sys.platform
    return WINDOWS_BASH_TOOL_SPEC if target.startswith("win") else BASH_TOOL_SPEC


class ToolRegistry:
    """Registry mapping tool names to schemas and execution handlers."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._before_hooks: list[Callable[[dict[str, Any], str], dict[str, Any] | None]] = []

    def add_before_hook(self, hook: Callable[[dict[str, Any], str], dict[str, Any] | None]) -> None:
        self._before_hooks.append(hook)

    def register(self, spec: ToolSpec) -> None:
        self._tools[spec.name] = spec

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def all(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def schemas(self) -> list[dict[str, Any]]:
        return [spec.schema for spec in self._tools.values()]

    def allowed_tools(self) -> dict[str, dict[str, Any]]:
        return {spec.name: spec.schema for spec in self._tools.values()}

    def execute(
        self,
        action: dict[str, Any],
        *,
        env: Any,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        name = action.get("tool_name") or "bash"
        cwd = getattr(getattr(env, "config", None), "cwd", "") or os.getcwd()
        for hook in self._before_hooks:
            if blocked := hook(action, cwd):
                return blocked
        if name in SHELL_TOOL_NAMES:
            if cancel_event is not None and "cancel_event" in inspect.signature(env.execute).parameters:
                return env.execute(action, cancel_event=cancel_event)
            return env.execute(action)
        spec = self.get(name)
        if spec is None:
            return {"output": "", "returncode": 1, "exception_info": f"Unknown tool: {name}"}
        try:
            return spec.handler(action.get("args", {}), cwd)
        except Exception as e:
            return {
                "output": "",
                "returncode": -1,
                "exception_info": f"Error executing {name}: {e}",
                "extra": {"exception_type": type(e).__name__, "exception": str(e)},
            }


def create_tool_registry(tool_names: list[str] | None = None, *, platform: str | None = None) -> ToolRegistry:
    """Build a ToolRegistry from built-in tool names (defaults to ['bash'])."""
    registry = ToolRegistry()
    for name in tool_names or ["bash"]:
        if name in SHELL_TOOL_NAMES:
            registry.register(get_platform_bash_spec(platform))
            continue
        if name not in BUILTIN_TOOLS:
            raise ValueError(f"Unknown tool '{name}'. Available: {sorted(BUILTIN_TOOLS)}")
        registry.register(BUILTIN_TOOLS[name])
    return registry


__all__ = [
    "BASH_TOOL_SPEC",
    "BUILTIN_TOOLS",
    "SHELL_TOOL_NAMES",
    "ToolRegistry",
    "ToolSpec",
    "WINDOWS_BASH_TOOL_SPEC",
    "create_tool_registry",
    "get_platform_bash_spec",
]

"""Tool registry and built-in complementary tool definitions."""

from __future__ import annotations

import os
from typing import Any

from minisweagent.models.utils.actions_toolcall import BASH_TOOL
from minisweagent.tools.base import ToolSpec
from minisweagent.tools.deepseek_tools import OCR_FILE_SPEC, WEB_FETCH_SPEC, WEB_SEARCH_SPEC
from minisweagent.tools.files import EDIT_FILE_SPEC, READ_FILE_SPEC, WRITE_FILE_SPEC


def _bash_placeholder(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    raise RuntimeError("bash tool must be executed via Environment.execute()")


BASH_TOOL_SPEC = ToolSpec(
    name="bash",
    label="Bash",
    icon="⚡",
    read_only=False,
    schema=BASH_TOOL,
    handler=_bash_placeholder,
    format_input=lambda args: f"$ {args.get('command', '')}",
)

BUILTIN_TOOLS: dict[str, ToolSpec] = {
    "bash": BASH_TOOL_SPEC,
    "read_file": READ_FILE_SPEC,
    "edit_file": EDIT_FILE_SPEC,
    "write_file": WRITE_FILE_SPEC,
    "web_search": WEB_SEARCH_SPEC,
    "web_fetch": WEB_FETCH_SPEC,
    "ocr_file": OCR_FILE_SPEC,
}


class ToolRegistry:
    """Registry mapping tool names to schemas and execution handlers."""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}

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

    def execute(self, action: dict[str, Any], *, env: Any) -> dict[str, Any]:
        name = action.get("tool_name") or "bash"
        if name == "bash":
            return env.execute(action)
        spec = self.get(name)
        if spec is None:
            return {"output": "", "returncode": 1, "exception_info": f"Unknown tool: {name}"}
        cwd = getattr(getattr(env, "config", None), "cwd", "") or os.getcwd()
        try:
            return spec.handler(action.get("args", {}), cwd)
        except Exception as e:
            return {
                "output": "",
                "returncode": -1,
                "exception_info": f"Error executing {name}: {e}",
                "extra": {"exception_type": type(e).__name__, "exception": str(e)},
            }


def create_tool_registry(tool_names: list[str] | None = None) -> ToolRegistry:
    """Build a ToolRegistry from built-in tool names (defaults to ['bash'])."""
    registry = ToolRegistry()
    for name in tool_names or ["bash"]:
        if name not in BUILTIN_TOOLS:
            raise ValueError(f"Unknown tool '{name}'. Available: {sorted(BUILTIN_TOOLS)}")
        registry.register(BUILTIN_TOOLS[name])
    return registry


__all__ = [
    "BASH_TOOL_SPEC",
    "BUILTIN_TOOLS",
    "ToolRegistry",
    "ToolSpec",
    "create_tool_registry",
]

"""Windows-specific bash/cmd tool schema isolated from POSIX BASH_TOOL."""

from __future__ import annotations

from typing import Any

from minisweagent.tools.base import ToolSpec

WINDOWS_BASH_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": (
            "Execute a command on Windows (cmd.exe with UTF-8 codepage 65001 enabled automatically). "
            "Use Windows syntax (`set VAR=val && cmd`, `rmdir /s /q`, `where`, `findstr`), "
            "or `powershell -NoProfile -Command \"[Console]::OutputEncoding=[Text.Encoding]::UTF8; ...\"`. "
            "Prefer `read_file`/`edit_file`/`write_file` for files. `python` automatically falls back to `py` if needed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The Windows cmd.exe command to execute.",
                }
            },
            "required": ["command"],
        },
    },
}


def _windows_bash_placeholder(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    raise RuntimeError("Windows bash tool must be executed via WindowsLocalEnvironment.execute()")


WINDOWS_BASH_TOOL_SPEC = ToolSpec(
    name="bash",
    label="WinShell",
    icon="🪟",
    read_only=False,
    schema=WINDOWS_BASH_TOOL,
    handler=_windows_bash_placeholder,
    format_input=lambda args: f"cmd> {args.get('command', '')}",
)

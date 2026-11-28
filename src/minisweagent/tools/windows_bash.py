"""Windows-specific bash/cmd tool schema isolated from POSIX BASH_TOOL."""

from __future__ import annotations

from typing import Any

from minisweagent.tools.base import ToolSpec

WINDOWS_BASH_TOOL: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "powershell",
        "description": (
            "Execute a PowerShell command on Windows via `-EncodedCommand` (UTF-16LE Base64) with UTF-8 encoding enabled. "
            "Safely handles Chinese characters, spaces in paths, and quotes. "
            "Use PowerShell 5.1 syntax (`;` instead of `&&` to chain commands, `$env:VAR='val'`, `Get-ChildItem`, "
            "`Remove-Item -Recurse -Force`, `py -c \"...\"`, `Write-Output COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`). "
            "Supports optional `cwd` parameter. Prefer `read_file`/`edit_file`/`write_file`/`list_dir`/`grep_files` for files/search. "
            "`python` automatically falls back to `py` if needed."
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The PowerShell command/script to execute.",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional working directory for this command (defaults to workspace root).",
                },
            },
            "required": ["command"],
        },
    },
}


def _windows_bash_placeholder(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    raise RuntimeError("Windows powershell tool must be executed via WindowsLocalEnvironment.execute()")


WINDOWS_BASH_TOOL_SPEC = ToolSpec(
    name="powershell",
    label="PowerShell",
    icon="🪟",
    read_only=False,
    schema=WINDOWS_BASH_TOOL,
    handler=_windows_bash_placeholder,
    format_input=lambda args: f"PS [{args['cwd']}]> {args.get('command', '')}"
    if args.get("cwd")
    else f"PS> {args.get('command', '')}",
)

"""Local file tools: read_file, edit_file, and write_file."""

from __future__ import annotations

import difflib
import os
from pathlib import Path
from typing import Any

from minisweagent.tools.base import ToolSpec

_MAX_READ_LINES = 400
_MAX_DIFF_LINES = 200


def _resolve_path(path_str: str, cwd: str) -> Path:
    """Resolve a path relative to cwd (or os.getcwd() if cwd is empty)."""
    p = Path(path_str).expanduser()
    if p.is_absolute():
        return p
    base = Path(cwd) if cwd else Path(os.getcwd())
    return base / p


def _err(msg: str) -> dict[str, Any]:
    return {"output": "", "returncode": 1, "exception_info": msg}


def _read_file_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    path_str = str(args.get("path", "")).strip()
    if not path_str:
        return _err("Missing required argument: path")
    target = _resolve_path(path_str, cwd)
    if not target.exists():
        return _err(f"File not found: {target}")
    if target.is_dir():
        return _err(f"Path is a directory, not a file: {target}")

    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    start_line = max(1, int(args.get("start_line") or 1))
    raw_end = args.get("end_line")
    end_line = min(total, int(raw_end)) if raw_end is not None else min(total, start_line + _MAX_READ_LINES - 1)
    if end_line - start_line + 1 > _MAX_READ_LINES:
        end_line = start_line + _MAX_READ_LINES - 1

    if total == 0:
        return {"output": f"[{target}] (empty file, 0 lines)", "returncode": 0, "exception_info": ""}
    if start_line > total:
        return _err(f"start_line ({start_line}) exceeds file length ({total} lines)")

    numbered = [f"L{idx}: {lines[idx - 1]}" for idx in range(start_line, end_line + 1)]
    header = f"[{target}] lines {start_line}-{end_line} of {total}"
    if end_line < total:
        header += f" (truncated; pass start_line={end_line + 1} to continue)"
    return {"output": header + "\n" + "\n".join(numbered), "returncode": 0, "exception_info": ""}


def _edit_file_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    path_str = str(args.get("path", "")).strip()
    old_str = args.get("old_str")
    new_str = args.get("new_str")
    if not path_str:
        return _err("Missing required argument: path")
    if not isinstance(old_str, str) or not old_str:
        return _err("old_str must be a non-empty string")
    if not isinstance(new_str, str):
        return _err("new_str must be a string")

    target = _resolve_path(path_str, cwd)
    if not target.exists():
        return _err(f"File not found: {target}")
    if target.is_dir():
        return _err(f"Path is a directory, not a file: {target}")

    content = target.read_text(encoding="utf-8", errors="replace")
    count = content.count(old_str)
    if count == 0:
        return _err(f"old_str not found in {target}")
    if count > 1:
        return _err(f"old_str matched {count} times in {target}; provide more context to make it unique")

    updated = content.replace(old_str, new_str, 1)
    target.write_text(updated, encoding="utf-8")

    diff_lines = list(
        difflib.unified_diff(
            content.splitlines(),
            updated.splitlines(),
            fromfile=f"a/{target.name}",
            tofile=f"b/{target.name}",
            lineterm="",
        )
    )
    if len(diff_lines) > _MAX_DIFF_LINES:
        diff_lines = diff_lines[:_MAX_DIFF_LINES] + [f"... (diff truncated at {_MAX_DIFF_LINES} lines)"]
    diff_text = "\n".join(diff_lines) if diff_lines else "(no content change)"
    return {"output": diff_text, "returncode": 0, "exception_info": ""}


def _write_file_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    path_str = str(args.get("path", "")).strip()
    content = args.get("content")
    overwrite = bool(args.get("overwrite", False))
    if not path_str:
        return _err("Missing required argument: path")
    if not isinstance(content, str):
        return _err("content must be a string")

    target = _resolve_path(path_str, cwd)
    if target.exists():
        if target.is_dir():
            return _err(f"Path is a directory: {target}")
        if not overwrite:
            return _err(f"File already exists: {target}. Set overwrite=true to replace or use edit_file.")

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8")
    n_lines = len(content.splitlines())
    n_bytes = len(content.encode("utf-8"))
    return {"output": f"Wrote {n_lines} lines ({n_bytes} bytes) to {target}", "returncode": 0, "exception_info": ""}


def _read_summary(args: dict[str, Any]) -> str:
    name = Path(str(args.get("path", ""))).name or str(args.get("path", ""))
    s, e = args.get("start_line"), args.get("end_line")
    if s is not None or e is not None:
        return f"{name}:{s or 1}-{e or ''}"
    return name


def _read_input(args: dict[str, Any]) -> str:
    parts = [repr(args.get("path", ""))]
    if args.get("start_line") is not None:
        parts.append(f"start_line={args['start_line']}")
    if args.get("end_line") is not None:
        parts.append(f"end_line={args['end_line']}")
    return f"read_file({', '.join(parts)})"


READ_FILE_SPEC = ToolSpec(
    name="read_file",
    label="Read",
    icon="📄",
    read_only=True,
    handler=_read_file_handler,
    summarize=_read_summary,
    format_input=_read_input,
    schema={
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a local text file with line numbers and optional line range.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path (absolute or relative to workspace)"},
                    "start_line": {"type": "integer", "description": "1-based start line (default 1)"},
                    "end_line": {"type": "integer", "description": "1-based inclusive end line (max 400 lines per read)"},
                },
                "required": ["path"],
            },
        },
    },
)

EDIT_FILE_SPEC = ToolSpec(
    name="edit_file",
    label="Edit",
    icon="✏️",
    read_only=False,
    handler=_edit_file_handler,
    summarize=lambda args: Path(str(args.get("path", ""))).name or str(args.get("path", "")),
    format_input=lambda args: f"edit_file({args.get('path', '')!r})",
    schema={
        "type": "function",
        "function": {
            "name": "edit_file",
            "description": "Replace a unique exact substring in a local file and return a unified diff.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to edit"},
                    "old_str": {"type": "string", "description": "Exact existing text to replace (must appear once)"},
                    "new_str": {"type": "string", "description": "Replacement text"},
                },
                "required": ["path", "old_str", "new_str"],
            },
        },
    },
)

WRITE_FILE_SPEC = ToolSpec(
    name="write_file",
    label="Write",
    icon="📝",
    read_only=False,
    handler=_write_file_handler,
    summarize=lambda args: Path(str(args.get("path", ""))).name or str(args.get("path", "")),
    format_input=lambda args: f"write_file({args.get('path', '')!r}, overwrite={bool(args.get('overwrite', False))})",
    schema={
        "type": "function",
        "function": {
            "name": "write_file",
            "description": "Create a new file (or overwrite an existing file when overwrite=true), creating parent dirs.",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "File path to write"},
                    "content": {"type": "string", "description": "Full file content"},
                    "overwrite": {"type": "boolean", "description": "Set true to overwrite existing file (default false)"},
                },
                "required": ["path", "content"],
            },
        },
    },
)

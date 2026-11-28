"""Local file tools: read_file, edit_file, and write_file."""

from __future__ import annotations

import difflib
import os
import re
from pathlib import Path
from typing import Any

from minisweagent.tools.base import ToolSpec
from minisweagent.utils.images import is_image_path, load_image_file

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
    if is_image_path(target):
        try:
            img = load_image_file(target)
        except Exception as e:
            return _err(str(e))
        return {
            "output": f"[Image loaded: {img.name} ({img.mime_type}, {img.summary()}) — attached for visual inspection]",
            "returncode": 0,
            "exception_info": "",
            "extra": {"attached_images": [img]},
        }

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
    if is_image_path(target):
        try:
            img = load_image_file(target)
        except Exception as e:
            return _err(str(e))
        return {
            "output": f"[Image loaded: {img.name} ({img.mime_type}, {img.summary()}) — attached for visual inspection]",
            "returncode": 0,
            "exception_info": "",
            "extra": {"attached_images": [img]},
        }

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
            "description": "Read a local text file with line numbers, or load a local image (.png/.jpg/.gif/.webp) for visual inspection.",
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

_SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}
_MAX_GREP_FILE_BYTES = 2 * 1024 * 1024


def _list_dir_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    path_str = str(args.get("path") or ".").strip() or "."
    pattern = str(args.get("pattern") or "*").strip() or "*"
    recursive = bool(args.get("recursive", False))
    max_entries = max(1, min(int(args.get("max_entries") or 200), 1000))
    target = _resolve_path(path_str, cwd)
    if not target.exists():
        return _err(f"Directory not found: {target}")
    if not target.is_dir():
        return _err(f"Not a directory: {target}")

    iterator = target.rglob(pattern) if recursive else target.glob(pattern)
    entries: list[str] = []
    truncated = False
    for entry in sorted(iterator, key=lambda p: (not p.is_dir(), str(p).lower())):
        rel = entry.relative_to(target)
        if recursive and any(part in _SKIP_DIRS for part in rel.parts[:-1]):
            continue
        if len(entries) >= max_entries:
            truncated = True
            break
        suffix = "/" if entry.is_dir() else f" ({entry.stat().st_size} B)"
        entries.append(f"{rel.as_posix()}{suffix}")

    if not entries:
        return {"output": "(empty directory)", "returncode": 0, "exception_info": ""}
    if truncated:
        entries.append(f"... (truncated at {max_entries} entries)")
    return {"output": "\n".join(entries), "returncode": 0, "exception_info": ""}


def _grep_files_handler(args: dict[str, Any], cwd: str) -> dict[str, Any]:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return _err("Missing required argument: pattern")
    flags = re.IGNORECASE if args.get("ignore_case") else 0
    try:
        regex = re.compile(pattern, flags)
    except re.error as e:
        return _err(f"Invalid regex pattern: {e}")

    path_str = str(args.get("path") or ".").strip() or "."
    glob_pat = str(args.get("glob") or "*").strip() or "*"
    max_matches = max(1, min(int(args.get("max_matches") or 100), 500))
    target = _resolve_path(path_str, cwd)
    if not target.exists():
        return _err(f"Path not found: {target}")

    files = [target] if target.is_file() else sorted(target.rglob(glob_pat))
    matches: list[str] = []
    truncated = False
    for file_path in files:
        if not file_path.is_file():
            continue
        if target.is_dir():
            rel = file_path.relative_to(target)
            if any(part in _SKIP_DIRS for part in rel.parts[:-1]):
                continue
            display_path = rel.as_posix()
        else:
            display_path = file_path.name
        try:
            if file_path.stat().st_size > _MAX_GREP_FILE_BYTES:
                continue
            raw_head = file_path.read_bytes()[:1024]
            if b"\x00" in raw_head:
                continue
            text = file_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue

        for line_no, line in enumerate(text.splitlines(), start=1):
            if regex.search(line):
                snippet = line[:300] + ("..." if len(line) > 300 else "")
                matches.append(f"{display_path}:{line_no}: {snippet}")
                if len(matches) >= max_matches:
                    truncated = True
                    break
        if truncated:
            break

    if not matches:
        return {"output": "(no matches)", "returncode": 0, "exception_info": ""}
    if truncated:
        matches.append(f"... (truncated at {max_matches} matches)")
    return {"output": "\n".join(matches), "returncode": 0, "exception_info": ""}


LIST_DIR_SPEC = ToolSpec(
    name="list_dir",
    label="List",
    icon="📁",
    read_only=True,
    handler=_list_dir_handler,
    summarize=lambda args: str(args.get("path") or "."),
    format_input=lambda args: f"list_dir({args.get('path', '.')!r})",
    schema={
        "type": "function",
        "function": {
            "name": "list_dir",
            "description": "List files and directories with full Unicode/Chinese path support (no shell quoting issues).",
            "parameters": {
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "Directory path (default '.')"},
                    "pattern": {"type": "string", "description": "Optional glob pattern (e.g. '*.py', '01_*')"},
                    "recursive": {"type": "boolean", "description": "Recurse into subdirectories (default false)"},
                    "max_entries": {"type": "integer", "description": "Max entries to return (default 200, max 1000)"},
                },
            },
        },
    },
)

GREP_FILES_SPEC = ToolSpec(
    name="grep_files",
    label="Grep",
    icon="🔎",
    read_only=True,
    handler=_grep_files_handler,
    summarize=lambda args: str(args.get("pattern") or "")[:30],
    format_input=lambda args: f"grep_files({args.get('pattern', '')!r}, path={args.get('path', '.')!r})",
    schema={
        "type": "function",
        "function": {
            "name": "grep_files",
            "description": "Search text/regex across local files with full UTF-8/Chinese support.",
            "parameters": {
                "type": "object",
                "properties": {
                    "pattern": {"type": "string", "description": "Regex or text pattern to search for"},
                    "path": {"type": "string", "description": "File or directory path (default '.')"},
                    "glob": {"type": "string", "description": "Optional filename glob filter (e.g. '*.md', '*.py')"},
                    "ignore_case": {"type": "boolean", "description": "Case-insensitive search (default false)"},
                    "max_matches": {"type": "integer", "description": "Max matches to return (default 100, max 500)"},
                },
                "required": ["pattern"],
            },
        },
    },
)

"""Pi-inspired pre-execution risk assessment with script content inspection and cwd boundary checks."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_COMPLETION_CMDS = {
    "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
    "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'",
    'echo "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"',
}

_READ_ONLY_TOOLS = {"read_file", "web_search", "web_fetch", "ocr_file"}

_SELF_UNINSTALL_PATTERNS = [
    re.compile(r"\b(uv\s+tool\s+uninstall|pip\s+uninstall|pipx\s+uninstall)\b.*\b(better-mini-swe-agent|mini-swe-agent)\b", re.I),
    re.compile(r"(\.local[/\\]bin[/\\]mini|uv[/\\]tools[/\\]better-mini-swe-agent|\.better-mini-swe-agent)", re.I),
]

_DESTRUCTIVE_PATTERNS = [
    (re.compile(r"\brm\s+-[^\n]*[rf][^\n]*\b", re.I), "递归/强制删除命令 (rm)"),
    (re.compile(r"\b(rmdir|rd)\s+[^\n]*(/s|/q)", re.I), "递归删除目录命令 (rmdir /s)"),
    (re.compile(r"\bRemove-Item\b[^\n]*-Recurse", re.I), "PowerShell 递归删除 (Remove-Item -Recurse)"),
    (re.compile(r"\b(taskkill\s+/f|kill\s+-9|Stop-Process\s+-Force)\b", re.I), "强制终止进程"),
    (re.compile(r"\b(mkfs|diskpart|format\s+[a-z]:|dd\s+if=)\b", re.I), "磁盘/格式化高危命令"),
]

_SCRIPT_EXEC_RE = re.compile(
    r"""(?:^|[;&|]\s*)(?:(?:py|python3?|powershell(?:\.exe)?|pwsh(?:\.exe)?|bash|sh|cmd(?:\.exe)?)\s+(?:[^\n]*?\s)?|(?:\./|\.\\))?["']?([^\s"'|;&]+\.(?:py|ps1|bat|cmd|sh))["']?""",
    re.I,
)

_RISKY_SCRIPT_NAME_RE = re.compile(r"(uninstall|remove|cleanup|wipe|purge|destroy|reset)", re.I)
_RISKY_SCRIPT_CONTENT_RE = re.compile(
    r"(uninstall|better-mini-swe-agent|mini-swe-agent|Remove-Item|rmtree|rmdir\s+/s|rm\s+-rf|taskkill|Stop-Process|kill\s+-9)",
    re.I,
)


@dataclass
class RiskAssessment:
    """Result of evaluating a tool call before execution."""

    requires_confirmation: bool
    reason: str = ""
    script_preview: str = ""


def _is_within(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _resolve_target(path_str: str, cwd: str) -> Path:
    p = Path(path_str).expanduser()
    if p.is_absolute():
        return p
    base = Path(cwd) if cwd else Path(os.getcwd())
    return base / p


def _read_script_preview(script_path: Path, max_lines: int = 25, max_chars: int = 1200) -> str:
    try:
        text = script_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    lines = text.splitlines()[:max_lines]
    preview = "\n".join(lines)
    if len(preview) > max_chars:
        preview = preview[:max_chars] + "\n... (truncated)"
    return preview


def assess_tool_action(action: dict[str, Any], cwd: str) -> RiskAssessment:
    """Inspect tool arguments and local scripts for destructive, self-modifying, or out-of-cwd actions."""
    tool_name = action.get("tool_name") or "bash"
    if tool_name in _READ_ONLY_TOOLS:
        return RiskAssessment(False)

    cwd_path = Path(cwd or os.getcwd()).resolve()
    args = action.get("args") if isinstance(action.get("args"), dict) else {}

    if tool_name in ("write_file", "edit_file"):
        path_str = str(args.get("path", "")).strip()
        if not path_str:
            return RiskAssessment(False)
        target = _resolve_target(path_str, str(cwd_path))
        if not _is_within(target, cwd_path):
            return RiskAssessment(True, reason=f"修改工作目录外的文件: {target}")
        return RiskAssessment(False)

    if tool_name != "bash":
        return RiskAssessment(False)

    cmd = str(action.get("command") or args.get("command") or "").strip()
    if not cmd or cmd in _COMPLETION_CMDS:
        return RiskAssessment(False)

    for pat in _SELF_UNINSTALL_PATTERNS:
        if pat.search(cmd):
            return RiskAssessment(True, reason="涉及卸载或修改当前 Agent 运行环境自身")

    for pat, desc in _DESTRUCTIVE_PATTERNS:
        if pat.search(cmd):
            return RiskAssessment(True, reason=desc)

    for match in _SCRIPT_EXEC_RE.finditer(cmd):
        script_token = match.group(1)
        script_path = _resolve_target(script_token, str(cwd_path))
        if script_path.is_file():
            preview = _read_script_preview(script_path)
            if _RISKY_SCRIPT_NAME_RE.search(script_path.name) or _RISKY_SCRIPT_CONTENT_RE.search(preview):
                return RiskAssessment(
                    True,
                    reason=f"执行高危本地脚本: {script_path.name}",
                    script_preview=preview,
                )
        elif _RISKY_SCRIPT_NAME_RE.search(script_token):
            return RiskAssessment(True, reason=f"执行高危命名脚本: {script_token}")

    # Catch delete commands targeting home or absolute paths outside cwd
    if re.search(r"\b(del|erase|rm|rmdir|rd|Remove-Item)\b", cmd, re.I):
        try:
            tokens = shlex.split(cmd, posix=(os.name != "nt"))
        except ValueError:
            tokens = cmd.split()
        for tok in tokens[1:]:
            if tok.startswith(("-", "/")):
                continue
            if "~" in tok or ":" in tok or tok.startswith(("/", "\\")):
                target = _resolve_target(tok, str(cwd_path))
                if not _is_within(target, cwd_path):
                    return RiskAssessment(True, reason=f"删除工作目录外路径: {target}")

    return RiskAssessment(False)

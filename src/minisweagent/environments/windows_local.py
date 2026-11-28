"""Windows-specific local shell environment with UTF-8 codepage lock and dynamic OEM fallback."""

from __future__ import annotations

import codecs
import ctypes
import os
import platform
import re
import shutil
import subprocess
import sys
from collections.abc import Callable
from typing import Any

from minisweagent.environments.local import LocalEnvironmentConfig
from minisweagent.exceptions import Submitted
from minisweagent.utils.serialize import recursive_merge

_PY_CMD_RE = re.compile(r"(^|[&|;]\s*)(?:python3|python)(?=\s|$)")


def get_windows_fallbacks() -> list[str]:
    """Return deduplicated Windows console/OEM encodings in priority order."""
    if not sys.platform.startswith("win"):
        return []
    k32 = ctypes.windll.kernel32
    candidates = [f"cp{k32.GetConsoleOutputCP()}", f"cp{k32.GetOEMCP()}", "mbcs"]
    seen: set[str] = set()
    result: list[str] = []
    for enc in candidates:
        if enc in ("cp0", "") or enc in seen:
            continue
        seen.add(enc)
        result.append(enc)
    return result


def decode_output(
    raw: bytes,
    *,
    fallbacks: list[str] | None = None,
    is_windows: bool | None = None,
) -> tuple[str, str | None]:
    """Decode subprocess bytes: BOM -> strict UTF-8 -> Windows CP/OEM -> mbcs/utf-8 replace."""
    if not raw:
        return "", None

    for bom, enc in (
        (codecs.BOM_UTF8, "utf-8-sig"),
        (codecs.BOM_UTF16_LE, "utf-16"),
        (codecs.BOM_UTF16_BE, "utf-16"),
    ):
        if raw.startswith(bom):
            return raw.decode(enc, errors="replace"), None

    try:
        return raw.decode("utf-8"), None
    except UnicodeDecodeError:
        pass

    for enc in fallbacks if fallbacks is not None else get_windows_fallbacks():
        try:
            return raw.decode(enc), enc
        except (UnicodeDecodeError, LookupError):
            continue

    win = sys.platform.startswith("win") if is_windows is None else is_windows
    final_enc = "mbcs" if win else "utf-8"
    return raw.decode(final_enc, errors="replace"), f"{final_enc}+replace"


def init_windows_console_utf8() -> None:
    """Configure UTF-8 env vars and Windows console codepage 65001 (safe without console)."""
    os.environ.setdefault("PYTHONIOENCODING", "utf-8")
    os.environ.setdefault("PYTHONUTF8", "1")
    if sys.platform.startswith("win"):
        try:
            k32 = ctypes.windll.kernel32
            k32.SetConsoleOutputCP(65001)
            k32.SetConsoleCP(65001)
        except Exception:
            pass


def rewrite_python_command(command: str, *, which: Callable[[str], str | None] = shutil.which) -> str:
    """Fallback leading `python`/`python3` to `py` on Windows when only `py.exe` is in PATH."""
    if which("python") or which("python3") or not which("py"):
        return command
    stripped = command.lstrip()
    if stripped.startswith(('"', "'")):
        return command
    return _PY_CMD_RE.sub(lambda m: f"{m.group(1)}py", command, count=1)


def build_windows_cmdline(command: str) -> list[str]:
    """Wrap command with `chcp 65001>nul & <cmd>` so UTF-8 works even if chcp fails."""
    return ["cmd.exe", "/d", "/s", "/c", f"chcp 65001>nul & {command}"]


def _kill_process_tree(process: subprocess.Popen[bytes]) -> None:
    if sys.platform.startswith("win"):
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(process.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                timeout=5,
                check=False,
            )
        except Exception:
            pass
    process.kill()


class WindowsLocalEnvironment:
    """Windows-only local command execution environment isolated from POSIX LocalEnvironment."""

    def __init__(self, *, config_class: type = LocalEnvironmentConfig, **kwargs: Any) -> None:
        self.config = config_class(**kwargs)
        init_windows_console_utf8()

    def execute(self, action: dict, cwd: str = "", *, timeout: int | None = None) -> dict[str, Any]:
        """Execute a command in a detached Windows cmd.exe and decode output safely."""
        command = rewrite_python_command(action.get("command", ""))
        cwd = cwd or self.config.cwd or os.getcwd()
        argv = build_windows_cmdline(command)
        env = os.environ | self.config.env | {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        effective_timeout = timeout or self.config.timeout
        fallback_enc: str | None = None
        try:
            process = subprocess.Popen(
                argv,
                cwd=cwd,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
            try:
                raw_out, _ = process.communicate(timeout=effective_timeout)
            except subprocess.TimeoutExpired:
                _kill_process_tree(process)
                raw_out, _ = process.communicate()
                text_out, _ = decode_output(raw_out)
                raise subprocess.TimeoutExpired(command, effective_timeout, output=text_out)
            text_out, fallback_enc = decode_output(raw_out)
            output: dict[str, Any] = {"output": text_out, "returncode": process.returncode, "exception_info": ""}
            if fallback_enc:
                output["extra"] = {"encoding_fallback": fallback_enc}
        except Exception as e:
            raw_err = getattr(e, "output", None)
            if isinstance(raw_err, bytes):
                raw_text, _ = decode_output(raw_err)
            else:
                raw_text = raw_err or ""
            output = {
                "output": raw_text,
                "returncode": -1,
                "exception_info": f"An error occurred while executing the command: {e}",
                "extra": {"exception_type": type(e).__name__, "exception": str(e)},
            }
        self._check_finished(output)
        return output

    def _check_finished(self, output: dict[str, Any]) -> None:
        lines = output.get("output", "").lstrip().splitlines(keepends=True)
        if lines and lines[0].strip() == "COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" and output["returncode"] == 0:
            submission = "".join(lines[1:])
            raise Submitted(
                {
                    "role": "exit",
                    "content": submission,
                    "extra": {"exit_status": "Submitted", "submission": submission},
                }
            )

    def get_template_vars(self, **kwargs: Any) -> dict[str, Any]:
        return recursive_merge(self.config.model_dump(), platform.uname()._asdict(), os.environ, kwargs)

    def serialize(self) -> dict[str, Any]:
        return {
            "info": {
                "config": {
                    "environment": self.config.model_dump(mode="json"),
                    "environment_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }

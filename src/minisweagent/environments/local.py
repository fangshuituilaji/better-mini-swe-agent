import os
import platform
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from minisweagent.exceptions import Submitted, UserInterruption
from minisweagent.utils.serialize import recursive_merge


class LocalEnvironmentConfig(BaseModel):
    cwd: str = ""
    env: dict[str, str] = {}
    timeout: int = 30


class LocalEnvironment:
    def __init__(self, *, config_class: type = LocalEnvironmentConfig, **kwargs):
        """This class executes bash commands directly on the local machine."""
        self.config = config_class(**kwargs)

    def execute(
        self,
        action: dict,
        cwd: str = "",
        *,
        timeout: int | None = None,
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Execute a command in the local environment and return the result as a dict."""
        command = action.get("command", "")
        base_cwd = Path(cwd or self.config.cwd or os.getcwd())
        req_cwd = (action.get("args") or {}).get("cwd") or action.get("cwd") or ""
        if req_cwd:
            p = Path(req_cwd)
            target_cwd = str(p if p.is_absolute() else (base_cwd / p).resolve())
        else:
            target_cwd = str(base_cwd)
        if not Path(target_cwd).is_dir():
            return {
                "output": f"Error: Working directory does not exist: {target_cwd}",
                "returncode": 1,
                "exception_info": "Invalid cwd",
            }
        try:
            result = _run(
                command,
                target_cwd,
                os.environ | self.config.env,
                timeout or self.config.timeout,
                cancel_event=cancel_event,
            )
            output = {"output": result.stdout, "returncode": result.returncode, "exception_info": ""}
        except UserInterruption:
            raise
        except Exception as e:
            raw_output = getattr(e, "output", None)
            raw_output = (
                raw_output.decode("utf-8", errors="replace") if isinstance(raw_output, bytes) else (raw_output or "")
            )
            output = {
                "output": raw_output,
                "returncode": -1,
                "exception_info": f"An error occurred while executing the command: {e}",
                "extra": {"exception_type": type(e).__name__, "exception": str(e)},
            }
        self._check_finished(output)
        return output

    def _check_finished(self, output: dict):
        """Raises Submitted if the output indicates task completion."""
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

    def get_template_vars(self, **kwargs) -> dict[str, Any]:
        return recursive_merge(self.config.model_dump(), platform.uname()._asdict(), os.environ, kwargs)

    def serialize(self) -> dict:
        return {
            "info": {
                "config": {
                    "environment": self.config.model_dump(mode="json"),
                    "environment_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                }
            }
        }


def _kill_process_group(process: subprocess.Popen[str]) -> None:
    if os.name == "posix":
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    else:
        process.kill()


def _run(
    command: str,
    cwd: str,
    env: dict[str, str],
    timeout: int,
    *,
    cancel_event: threading.Event | None = None,
) -> subprocess.CompletedProcess[str]:
    """Like subprocess.run, but kills the whole process group on timeout or cancellation."""
    process = subprocess.Popen(
        command,
        shell=True,
        text=True,
        cwd=cwd,
        env=env,
        encoding="utf-8",
        errors="replace",
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        start_new_session=os.name == "posix",
    )
    if cancel_event is None:
        try:
            stdout, _ = process.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            _kill_process_group(process)
            stdout, _ = process.communicate()
            raise subprocess.TimeoutExpired(command, timeout, output=stdout)
        return subprocess.CompletedProcess(command, process.returncode, stdout=stdout)

    chunks: list[str] = []

    def _reader() -> None:
        if process.stdout is not None:
            chunks.append(process.stdout.read())

    reader = threading.Thread(target=_reader, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    while process.poll() is None:
        if cancel_event.is_set():
            _kill_process_group(process)
            reader.join(timeout=1.0)
            raise UserInterruption(
                {
                    "role": "user",
                    "content": "[Command interrupted by user]",
                    "extra": {"interrupt_type": "UserCancel"},
                }
            )
        if time.monotonic() >= deadline:
            _kill_process_group(process)
            reader.join(timeout=1.0)
            raise subprocess.TimeoutExpired(command, timeout, output="".join(chunks))
        time.sleep(0.05)
    reader.join(timeout=2.0)
    return subprocess.CompletedProcess(command, process.returncode, stdout="".join(chunks))

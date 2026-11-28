"""Tests for Windows-isolated shell environment, UTF-8/OEM decoding, and platform tool isolation."""

import base64
import codecs

from minisweagent.environments import get_environment_class
from minisweagent.environments.local import LocalEnvironment
from minisweagent.environments.windows_local import (
    WindowsLocalEnvironment,
    build_windows_cmdline,
    build_windows_powershell_cmdline,
    decode_output,
    rewrite_python_command,
)
from minisweagent.tools import create_tool_registry


def test_decode_output_utf8_bom_gbk_emoji():
    assert decode_output(b"") == ("", None)
    assert decode_output("中文测试：你好😀🚀".encode("utf-8")) == ("中文测试：你好😀🚀", None)
    assert decode_output(codecs.BOM_UTF8 + "带BOM".encode("utf-8")) == ("带BOM", None)
    assert decode_output(codecs.BOM_UTF16_LE + "UTF16测试".encode("utf-16-le")) == ("UTF16测试", None)

    gbk_bytes = "GBK-1：中文测试".encode("gbk")
    text, enc = decode_output(gbk_bytes, fallbacks=["cp936", "mbcs"], is_windows=True)
    assert text == "GBK-1：中文测试"
    assert enc == "cp936"

    bad_bytes = b"\x80\x81\x82"
    # Force fallback failure so replace path is exercised
    text_rep, enc_rep = decode_output(bad_bytes, fallbacks=[], is_windows=False)
    assert "\ufffd" in text_rep
    assert enc_rep == "utf-8+replace"


def test_build_windows_cmdline_and_python_rewrite():
    cmd = 'py -c "import os; print(\'中文路径\')"'
    argv = build_windows_powershell_cmdline(cmd)
    assert argv[:6] == [
        "powershell.exe",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-EncodedCommand",
    ]
    decoded = base64.b64decode(argv[6]).decode("utf-16-le")
    assert "$ProgressPreference = 'SilentlyContinue'" in decoded
    assert "New-Object System.Text.UTF8Encoding($false)" in decoded
    assert "try { [Console]::OutputEncoding = $utf8NoBom } catch {}" in decoded
    assert "try { [Console]::InputEncoding = $utf8NoBom } catch {}" in decoded
    assert "$Error.Clear()" in decoded
    assert cmd in decoded
    assert build_windows_cmdline(cmd) == argv

    only_py = lambda name: "C:\\Windows\\py.exe" if name == "py" else None
    assert rewrite_python_command("python -V", which=only_py) == "py -V"
    assert rewrite_python_command("python3 script.py", which=only_py) == "py script.py"
    assert rewrite_python_command("echo hi && python -c 'print(1)'", which=only_py) == "echo hi && py -c 'print(1)'"
    assert rewrite_python_command('"C:\\my_python\\app.exe"', which=only_py) == '"C:\\my_python\\app.exe"'

    has_python = lambda name: "C:\\Python312\\python.exe" if name == "python" else None
    assert rewrite_python_command("python -V", which=has_python) == "python -V"


def test_platform_isolation_between_posix_and_windows():
    assert get_environment_class("local", platform="darwin") is LocalEnvironment
    assert get_environment_class("local", platform="linux") is LocalEnvironment
    assert get_environment_class("local", platform="win32") is WindowsLocalEnvironment

    posix_reg = create_tool_registry(["bash"], platform="darwin")
    win_reg = create_tool_registry(["bash"], platform="win32")
    assert posix_reg.get("bash").label == "Bash"
    assert posix_reg.get("bash").icon == "⚡"
    assert "cwd" in posix_reg.get("bash").schema["function"]["parameters"]["properties"]
    assert win_reg.get("bash") is None
    ps_spec = win_reg.get("powershell")
    assert ps_spec is not None
    assert ps_spec.label == "PowerShell"
    assert ps_spec.icon == "🪟"
    assert ps_spec.schema["function"]["name"] == "powershell"
    assert "cwd" in ps_spec.schema["function"]["parameters"]["properties"]


def test_chat_yaml_prompt_isolation_windows_vs_posix():
    from pathlib import Path

    import yaml
    from jinja2 import StrictUndefined, Template

    cfg = yaml.safe_load((Path(__file__).resolve().parents[2] / "src/minisweagent/config/chat.yaml").read_text("utf-8"))
    sys_tmpl = cfg["agent"]["system_template"]
    err_tmpl = cfg["model"]["format_error_template"]

    win_sys = Template(sys_tmpl, undefined=StrictUndefined).render(
        system="Windows", release="11", version="10.0.22631", machine="AMD64"
    )
    assert "powershell" in win_sys
    assert "Write-Output COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in win_sys
    assert "立刻终止" in win_sys
    assert "不会再有下一轮" in win_sys
    assert "bash" not in win_sys.lower()

    win_err = Template(err_tmpl, undefined=StrictUndefined).render(
        error="bad call", shell_tool="powershell", has_tool_calls=True, finish_reason="stop"
    )
    assert "`powershell`" in win_err
    assert "Write-Output COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in win_err
    assert "bash" not in win_err.lower()

    mac_sys = Template(sys_tmpl, undefined=StrictUndefined).render(
        system="Darwin", release="24.0.0", version="Darwin Kernel", machine="arm64"
    )
    assert "bash" in mac_sys
    assert "sed -i ''" in mac_sys
    assert "立刻终止" in mac_sys
    assert "不会再有下一轮" in mac_sys
    assert "powershell" not in mac_sys.lower()


def test_windows_check_finished_strips_bom_and_crlf():
    import pytest

    from minisweagent.exceptions import Submitted

    env = WindowsLocalEnvironment()
    with pytest.raises(Submitted) as exc_info:
        env._check_finished({"output": "\ufeffCOMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT\r\n", "returncode": 0})
    assert exc_info.value.messages[0]["extra"]["exit_status"] == "Submitted"

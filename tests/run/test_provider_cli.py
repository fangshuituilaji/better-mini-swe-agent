"""Tests for mini --version, default chat.yaml entry, and mini-extra provider CLI."""

from typer.testing import CliRunner

from minisweagent import __version__
from minisweagent.config.providers import load_settings
from minisweagent.run.mini import DEFAULT_CONFIG_FILE, app as mini_app
from minisweagent.run.utilities.config import configure_if_first_time
from minisweagent.run.utilities.provider import app as provider_app


def test_default_config_is_chat_yaml_and_version_flag():
    assert DEFAULT_CONFIG_FILE.name == "chat.yaml"
    runner = CliRunner()
    result = runner.invoke(mini_app, ["--version"])
    assert result.exit_code == 0
    assert f"better-mini-swe-agent {__version__}" in result.stdout


def test_provider_cli_add_use_list_remove_path(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    runner = CliRunner()

    res_path = runner.invoke(provider_app, ["path"])
    assert res_path.exit_code == 0
    assert str(settings_path) in res_path.stdout

    res_add = runner.invoke(
        provider_app,
        [
            "add",
            "my-gw",
            "--name",
            "My Gateway",
            "--protocol",
            "openai",
            "--base-url",
            "http://127.0.0.1:3425/v1",
            "--api-key",
            "sk-gw",
            "--model",
            "deepseek-chat",
            "--use",
        ],
    )
    assert res_add.exit_code == 0
    assert load_settings().active_provider == "my-gw"

    res_use = runner.invoke(provider_app, ["use", "magpie", "--model", "gpt-5.4"])
    assert res_use.exit_code == 0
    assert load_settings().active_provider == "magpie"
    assert load_settings().providers["magpie"].model == "gpt-5.4"

    res_list = runner.invoke(provider_app, ["list"])
    assert res_list.exit_code == 0
    assert "my-gw" in res_list.stdout
    assert "magpie" in res_list.stdout

    res_rm = runner.invoke(provider_app, ["remove", "my-gw"])
    assert res_rm.exit_code == 0
    assert "my-gw" not in load_settings().providers


def test_configure_if_first_time_skips_when_provider_exists(tmp_path, monkeypatch):
    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("MSWEA_CONFIGURED", raising=False)

    runner = CliRunner()
    runner.invoke(provider_app, ["use", "deepseek"])

    # Should return cleanly without prompting for stdin
    configure_if_first_time()


def test_tools_cli_show_set_clear(tmp_path, monkeypatch):
    from minisweagent.config.providers import get_deepseek_tools_config
    from minisweagent.run.utilities.tools_config import app as tools_app

    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    runner = CliRunner()

    res_set = runner.invoke(
        tools_app,
        ["set", "--api-key", "sk-tools-cli", "--base-url", "https://tools.example.com"],
    )
    assert res_set.exit_code == 0
    assert get_deepseek_tools_config().api_key == "sk-tools-cli"
    assert get_deepseek_tools_config().base_url == "https://tools.example.com"

    res_show = runner.invoke(tools_app, ["show"])
    assert res_show.exit_code == 0
    assert "DeepSeek Tools" in res_show.stdout

    res_clear = runner.invoke(tools_app, ["clear"])
    assert res_clear.exit_code == 0
    assert get_deepseek_tools_config().api_key == ""
    assert get_deepseek_tools_config().base_url == ""


def test_prompt_user_is_lazy_and_mini_version_runs_without_tty(monkeypatch):
    import os
    import subprocess
    import sys

    from minisweagent.agents.utils.prompt_user import _LazyPromptSession

    lazy = _LazyPromptSession()
    assert lazy._session is None

    env = dict(os.environ, MSWEA_SILENT_STARTUP="1")
    res = subprocess.run(
        [sys.executable, "-m", "minisweagent", "--version"],
        capture_output=True,
        text=True,
        env=env,
        timeout=15,
    )
    assert res.returncode == 0
    assert f"better-mini-swe-agent {__version__}" in res.stdout

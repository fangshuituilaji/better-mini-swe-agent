"""Tests for Pi-inspired pre-execution safety hook and script content inspection."""

from minisweagent.tools.safety import assess_tool_action


def test_safety_allows_normal_commands_and_readonly_tools(tmp_path):
    assert not assess_tool_action({"tool_name": "read_file", "args": {"path": "/etc/hosts"}}, str(tmp_path)).requires_confirmation
    assert not assess_tool_action({"tool_name": "bash", "command": "echo hello"}, str(tmp_path)).requires_confirmation
    assert not assess_tool_action(
        {"tool_name": "bash", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}, str(tmp_path)
    ).requires_confirmation
    assert not assess_tool_action(
        {"tool_name": "write_file", "args": {"path": "sub/a.txt", "content": "ok"}}, str(tmp_path)
    ).requires_confirmation


def test_safety_flags_self_uninstall_and_destructive_commands(tmp_path):
    res1 = assess_tool_action({"tool_name": "bash", "command": "uv tool uninstall better-mini-swe-agent"}, str(tmp_path))
    assert res1.requires_confirmation
    assert "卸载" in res1.reason

    res2 = assess_tool_action({"tool_name": "bash", "command": "rm -rf /tmp/some_dir"}, str(tmp_path))
    assert res2.requires_confirmation

    res3 = assess_tool_action({"tool_name": "bash", "command": "rmdir /s /q C:\\temp\\x"}, str(tmp_path))
    assert res3.requires_confirmation


def test_safety_inspects_local_script_content_and_out_of_cwd_writes(tmp_path):
    script = tmp_path / "cleanup_helper.ps1"
    script.write_text("Write-Host 'uninstalling...'\nuv tool uninstall better-mini-swe-agent\n", encoding="utf-8")

    res_script = assess_tool_action({"tool_name": "bash", "command": "powershell -File cleanup_helper.ps1"}, str(tmp_path))
    assert res_script.requires_confirmation
    assert "cleanup_helper.ps1" in res_script.reason
    assert "uv tool uninstall" in res_script.script_preview

    outside = tmp_path.parent / "outside.txt"
    res_write = assess_tool_action({"tool_name": "write_file", "args": {"path": str(outside)}}, str(tmp_path))
    assert res_write.requires_confirmation
    assert "工作目录外" in res_write.reason

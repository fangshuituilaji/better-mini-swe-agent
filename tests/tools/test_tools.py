"""Unit tests for built-in complementary tools, ToolRegistry, and LitellmModel multi-tool support."""

from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from minisweagent.models.litellm_model import LitellmModel
from minisweagent.models.utils.actions_toolcall import BASH_TOOL
from minisweagent.tools import BUILTIN_TOOLS, create_tool_registry


def test_read_file_tool(tmp_path):
    f = tmp_path / "sample.txt"
    f.write_text("alpha\nbeta\ngamma\ndelta\n", encoding="utf-8")
    spec = BUILTIN_TOOLS["read_file"]
    assert spec.read_only is True

    res_all = spec.handler({"path": "sample.txt"}, str(tmp_path))
    assert res_all["returncode"] == 0
    assert "L1: alpha" in res_all["output"]
    assert "L4: delta" in res_all["output"]

    res_slice = spec.handler({"path": str(f), "start_line": 2, "end_line": 3}, str(tmp_path))
    assert res_slice["returncode"] == 0
    assert "L2: beta" in res_slice["output"]
    assert "L3: gamma" in res_slice["output"]
    assert "L1: alpha" not in res_slice["output"]

    res_missing = spec.handler({"path": "nope.txt"}, str(tmp_path))
    assert res_missing["returncode"] == 1
    assert "not found" in res_missing["exception_info"].lower()

    res_dir = spec.handler({"path": str(tmp_path)}, str(tmp_path))
    assert res_dir["returncode"] == 1
    assert "directory" in res_dir["exception_info"].lower()


def test_edit_file_tool(tmp_path):
    f = tmp_path / "code.py"
    f.write_text("x = 1\ny = 2\nz = 1\n", encoding="utf-8")
    spec = BUILTIN_TOOLS["edit_file"]
    assert spec.read_only is False

    res_ok = spec.handler({"path": "code.py", "old_str": "y = 2", "new_str": "y = 42"}, str(tmp_path))
    assert res_ok["returncode"] == 0
    assert "-y = 2" in res_ok["output"]
    assert "+y = 42" in res_ok["output"]
    assert "y = 42" in f.read_text(encoding="utf-8")

    res_missing = spec.handler({"path": "code.py", "old_str": "not_here", "new_str": "a"}, str(tmp_path))
    assert res_missing["returncode"] == 1

    f.write_text("dup\ndup\n", encoding="utf-8")
    res_multi = spec.handler({"path": "code.py", "old_str": "dup", "new_str": "one"}, str(tmp_path))
    assert res_multi["returncode"] == 1
    assert "2 times" in res_multi["exception_info"]


def test_write_file_tool(tmp_path):
    spec = BUILTIN_TOOLS["write_file"]
    assert spec.read_only is False

    res_new = spec.handler({"path": "nested/dir/hello.txt", "content": "hi\n"}, str(tmp_path))
    assert res_new["returncode"] == 0
    assert (tmp_path / "nested/dir/hello.txt").read_text(encoding="utf-8") == "hi\n"

    res_refuse = spec.handler({"path": "nested/dir/hello.txt", "content": "new\n"}, str(tmp_path))
    assert res_refuse["returncode"] == 1
    assert "already exists" in res_refuse["exception_info"].lower()

    res_overwrite = spec.handler(
        {"path": "nested/dir/hello.txt", "content": "new\n", "overwrite": True}, str(tmp_path)
    )
    assert res_overwrite["returncode"] == 0
    assert (tmp_path / "nested/dir/hello.txt").read_text(encoding="utf-8") == "new\n"


def test_deepseek_search_fetch_ocr_mocked(tmp_path, monkeypatch):
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-test-key")

    mock_search_resp = MagicMock(ok=True)
    mock_search_resp.json.return_value = {
        "results": [{"title": "DeepSeek Docs", "url": "https://api-docs.deepseek.com", "summary": "Official docs"}]
    }
    with patch("minisweagent.tools.deepseek_tools.requests.post", return_value=mock_search_resp) as post_mock:
        res = BUILTIN_TOOLS["web_search"].handler({"query": "DeepSeek", "count": 3}, str(tmp_path))
    assert res["returncode"] == 0
    assert "DeepSeek Docs" in res["output"]
    assert post_mock.call_args.args[0].endswith("/v1/tools/search")
    assert post_mock.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-test-key"

    mock_fetch_resp = MagicMock(ok=True)
    mock_fetch_resp.json.return_value = {"title": "Guide", "content": "# Heading\n\nBody"}
    with patch("minisweagent.tools.deepseek_tools.requests.post", return_value=mock_fetch_resp) as post_mock:
        res = BUILTIN_TOOLS["web_fetch"].handler({"url": "https://example.com"}, str(tmp_path))
    assert res["returncode"] == 0
    assert "# Guide" in res["output"]
    assert post_mock.call_args.args[0].endswith("/v1/tools/fetch")

    sample_pdf = tmp_path / "doc.pdf"
    sample_pdf.write_bytes(b"%PDF-1.4\n")
    mock_ocr_resp = MagicMock(ok=True)
    mock_ocr_resp.json.return_value = {
        "page_count": 2,
        "pages": [
            {"index": 0, "text": "Page one text", "finish_reason": "stop"},
            {"index": 1, "text": "Page two text", "finish_reason": "stop"},
        ],
    }
    with patch("minisweagent.tools.deepseek_tools.requests.post", return_value=mock_ocr_resp) as post_mock:
        res = BUILTIN_TOOLS["ocr_file"].handler({"path": "doc.pdf", "start_page": 2, "end_page": 2}, str(tmp_path))
    assert res["returncode"] == 0
    assert "Page 2/2" in res["output"]
    assert "Page two text" in res["output"]
    assert "Page one text" not in res["output"]
    assert post_mock.call_args.args[0].endswith("/v1/tools/ocr")

    mock_err_resp = MagicMock(ok=False, status_code=401, text="Unauthorized")
    mock_err_resp.json.return_value = {"error": {"message": "Invalid key"}}
    with patch("minisweagent.tools.deepseek_tools.requests.post", return_value=mock_err_resp):
        res = BUILTIN_TOOLS["web_search"].handler({"query": "x"}, str(tmp_path))
    assert res["returncode"] == 1
    assert "HTTP 401: Invalid key" in res["exception_info"]


def test_tool_registry_unknown_raises():
    with pytest.raises(ValueError, match="Unknown tool"):
        create_tool_registry(["bash", "nonexistent_tool"])


def test_builtin_tools_have_distinct_icons():
    icons = [spec.icon for spec in BUILTIN_TOOLS.values()]
    assert all(isinstance(icon, str) and icon for icon in icons)
    assert len(icons) == len(set(icons))


def test_litellm_model_multitool_and_default_compatibility():
    default_model = LitellmModel(model_name="openai/gpt-4o")
    assert default_model._tool_schemas == [BASH_TOOL]
    assert default_model._allowed_tools is None

    multi_model = LitellmModel(model_name="openai/gpt-4o", tools=["bash", "read_file"])
    assert len(multi_model._tool_schemas) == 2
    tc = SimpleNamespace(
        id="call_1",
        function=SimpleNamespace(name="read_file", arguments='{"path": "README.md"}'),
    )
    resp = SimpleNamespace(
        choices=[SimpleNamespace(message=SimpleNamespace(tool_calls=[tc]), finish_reason="tool_calls")]
    )
    actions = multi_model._parse_actions(resp)
    assert actions == [{"tool_name": "read_file", "args": {"path": "README.md"}, "tool_call_id": "call_1"}]


def test_deepseek_tools_settings_resolution(tmp_path, monkeypatch):
    from minisweagent.config.providers import ProviderConfig, set_deepseek_tools_config, upsert_provider

    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_TOOLS_BASE_URL", raising=False)

    # Missing key shows helpful /tools hint
    missing = BUILTIN_TOOLS["web_search"].handler({"query": "hello"}, str(tmp_path))
    assert missing["returncode"] == 1
    assert "DEEPSEEK_API_KEY is not set" in missing["exception_info"]
    assert "/tools" in missing["exception_info"]

    # Fallback to providers.deepseek when env & tools.deepseek are unset
    upsert_provider(
        "deepseek",
        ProviderConfig(name="DeepSeek", protocol="openai", api_key="sk-from-provider", model="deepseek-chat"),
        activate=True,
    )
    mock_resp = MagicMock(ok=True)
    mock_resp.json.return_value = {"results": [{"title": "OK", "url": "https://example.com", "summary": "ok"}]}
    with patch("minisweagent.tools.deepseek_tools.requests.post", return_value=mock_resp) as post_mock:
        res = BUILTIN_TOOLS["web_search"].handler({"query": "ok"}, str(tmp_path))
    assert res["returncode"] == 0
    assert post_mock.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-from-provider"

    # Dedicated tools.deepseek overrides provider & env and supports ${ENV_VAR}
    monkeypatch.setenv("MY_DS_TOOLS_KEY", "sk-dedicated-tools")
    set_deepseek_tools_config(api_key="${MY_DS_TOOLS_KEY}", base_url="https://custom.deepseek.local/")
    with patch("minisweagent.tools.deepseek_tools.requests.post", return_value=mock_resp) as post_mock:
        res = BUILTIN_TOOLS["web_search"].handler({"query": "ok"}, str(tmp_path))
    assert res["returncode"] == 0
    assert post_mock.call_args.args[0] == "https://custom.deepseek.local/v1/tools/search"
    assert post_mock.call_args.kwargs["headers"]["Authorization"] == "Bearer sk-dedicated-tools"


def test_list_dir_and_grep_files_chinese(tmp_path):
    cn_dir = tmp_path / "01_文献综述"
    cn_dir.mkdir()
    (cn_dir / "笔记.md").write_text("# 标题一\n基于物理信息的方法\n# 标题二\n", encoding="utf-8")
    (cn_dir / "other.txt").write_text("hello world\n", encoding="utf-8")

    listed = BUILTIN_TOOLS["list_dir"].handler({"path": ".", "pattern": "01_*"}, str(tmp_path))
    assert listed["returncode"] == 0
    assert "01_文献综述/" in listed["output"]

    listed_rec = BUILTIN_TOOLS["list_dir"].handler({"path": ".", "recursive": True}, str(tmp_path))
    assert "01_文献综述/笔记.md" in listed_rec["output"]

    grepped = BUILTIN_TOOLS["grep_files"].handler(
        {"pattern": "^#", "path": "01_文献综述", "glob": "*.md"}, str(tmp_path)
    )
    assert grepped["returncode"] == 0
    assert "笔记.md:1: # 标题一" in grepped["output"]
    assert "笔记.md:3: # 标题二" in grepped["output"]


def test_observation_preserves_chinese_without_unicode_escape():
    from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

    obs = format_toolcall_observation_messages(
        actions=[{"tool_name": "list_dir", "tool_call_id": "c1", "args": {"path": "."}}],
        outputs=[{"returncode": 0, "output": "01_文献综述/\n基于物理信息", "exception_info": ""}],
        observation_template='{"returncode": {{ output.returncode }}, "output": {{ output.output | tojson }}}',
    )
    content = obs[0]["content"]
    assert "01_文献综述" in content
    assert "基于物理信息" in content
    assert "\\u6587" not in content


def test_powershell_tool_parse_and_registry_execute(tmp_path):
    from types import SimpleNamespace

    from minisweagent.models.utils.actions_toolcall import parse_toolcall_actions
    from minisweagent.tools import create_tool_registry

    win_reg = create_tool_registry(["bash"], platform="win32")
    tc = SimpleNamespace(
        id="ps_1",
        function=SimpleNamespace(name="powershell", arguments='{"command": "Write-Output ok", "cwd": "."}'),
    )
    actions = parse_toolcall_actions([tc], format_error_template="{{ error }}", allowed_tools=win_reg.allowed_tools())
    assert actions == [
        {
            "tool_name": "powershell",
            "command": "Write-Output ok",
            "args": {"command": "Write-Output ok", "cwd": "."},
            "tool_call_id": "ps_1",
        }
    ]

    class FakeEnv:
        def __init__(self, cwd):
            self.config = SimpleNamespace(cwd=str(cwd))
            self.seen = None

        def execute(self, action, cancel_event=None):
            self.seen = action
            return {"output": "ok\n", "returncode": 0, "exception_info": ""}

    env = FakeEnv(tmp_path)
    res = win_reg.execute(actions[0], env=env)
    assert res["returncode"] == 0
    assert env.seen["command"] == "Write-Output ok"


def test_read_file_loads_image_as_multimodal_attachment(tmp_path):
    import base64
    import json

    from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
    )
    img_path = tmp_path / "图1.png"
    img_path.write_bytes(png_bytes)

    res = BUILTIN_TOOLS["read_file"].handler({"path": "图1.png"}, str(tmp_path))
    assert res["returncode"] == 0
    assert "Image loaded: 图1.png" in res["output"]
    attached = res["extra"]["attached_images"]
    assert len(attached) == 1
    assert attached[0].mime_type == "image/png"
    assert attached[0].data_url.startswith("data:image/png;base64,")

    obs = format_toolcall_observation_messages(
        actions=[{"tool_name": "read_file", "tool_call_id": "rf_img", "args": {"path": "图1.png"}}],
        outputs=[res],
        observation_template="{{ output.output }}",
    )
    assert "attached_images" not in obs[0]["extra"]
    assert obs[0]["extra"]["images"][0]["name"] == "图1.png"
    json.dumps(obs)
    assert len(res["extra"]["attached_images"]) == 1

    edit_res = BUILTIN_TOOLS["edit_file"].handler({"path": "图1.png", "old_str": "a", "new_str": "b"}, str(tmp_path))
    assert edit_res["returncode"] == 1

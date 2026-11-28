"""Headless Textual UI tests for TuiAgent and MiniTuiApp."""

import asyncio
from pathlib import Path

import yaml

from textual.containers import Horizontal
from textual.widgets import Button, Markdown

from minisweagent.agents import get_agent
from minisweagent.agents.tui import (
    ChatInput,
    ChatScroll,
    LazyModel,
    MiniTuiApp,
    ThinkingCard,
    ToolCallCard,
    TuiAgent,
)
from minisweagent.environments.local import LocalEnvironment
from minisweagent.exceptions import FormatError
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output
from minisweagent.tools import create_tool_registry


def _make_tc_model(outputs_spec: list[tuple[str, list[dict]]]) -> DeterministicToolcallModel:
    outputs = []
    for i, (content, actions) in enumerate(outputs_spec):
        tc_actions = []
        tool_calls = []
        for j, action in enumerate(actions):
            tool_call_id = f"call_{i}_{j}"
            tc_actions.append({"command": action["command"], "tool_call_id": tool_call_id})
            tool_calls.append(
                {
                    "id": tool_call_id,
                    "type": "function",
                    "function": {"name": "bash", "arguments": f'{{"command": "{action["command"]}"}}'},
                }
            )
        outputs.append(make_toolcall_output(content, tool_calls, tc_actions))
    return DeterministicToolcallModel(outputs=outputs)


async def _wait_until(predicate, pilot, timeout: float = 3.0) -> None:
    elapsed = 0.0
    step = 0.05
    while elapsed < timeout:
        if predicate():
            return
        await pilot.pause(step)
        elapsed += step
    raise AssertionError("Timed out waiting for TUI condition")


def test_tui_tool_cards_collapse_expand_and_status():
    """Verify fixed input, collapsed tool cards by default, red/green status, and click-to-expand."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)
    format_err = FormatError(
        {
            "role": "user",
            "content": "No tool calls found in the response.",
            "extra": {"interrupt_type": "FormatError"},
        }
    )

    class _FormatErrorOnceModel(DeterministicToolcallModel):
        _raised = False

        def query(self, messages, **kwargs):
            if not self._raised:
                self._raised = True
                raise format_err
            return super().query(messages, **kwargs)

    base_outputs = _make_tc_model(
        [
            ("先执行一条成功命令", [{"command": "echo 'hello tui'"}]),
            ("再执行一条失败命令", [{"command": "echo 'boom' && exit 1"}]),
            ("全部完成", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
        ]
    ).config.outputs

    agent = TuiAgent(
        model=_FormatErrorOnceModel(outputs=base_outputs),
        env=LocalEnvironment(),
        **config,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            assert "border-left: thick" not in MiniTuiApp.CSS
            assert app.query_one("#input-box") is not None
            assert app.query_one("#input-prompt") is not None

            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("检查一下环境")
            await pilot.press("enter")

            await _wait_until(lambda: not app._busy and len(app.query(ToolCallCard)) == 2, pilot)
            cards = list(app.query(ToolCallCard))
            assert len(cards) == 2
            assert all(c.collapsed for c in cards)
            assert len(list(app.query(".assistant-header"))) >= 1

            assert cards[0].has_class("success")
            assert "[#4ade80]●[/]" in str(cards[0].title)
            assert "1 行" in str(cards[0].title)
            assert cards[1].has_class("error")
            assert "[#f87171]●[/]" in str(cards[1].title)

            # Click first two card titles to expand and inspect command + output
            titles = list(app.query("ToolCallCard CollapsibleTitle"))
            await pilot.click(titles[0])
            await pilot.click(titles[1])
            await pilot.pause()

            assert cards[0].collapsed is False
            assert "echo 'hello tui'" in cards[0].command_text
            assert "hello tui" in cards[0].output_text

            assert cards[1].collapsed is False
            assert "exit 1" in cards[1].command_text
            assert "boom" in cards[1].output_text

            svg = app.export_screenshot()
            assert "<svg" in svg

            # Exit via /exit in the fixed input box
            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert agent.n_calls == 4
    assert agent.messages[-1]["extra"]["exit_status"] == "Submitted"


def test_tui_multiturn_and_ctrl_j_newline():
    """Verify Ctrl+J inserts newline without submitting, and multi-turn conversation works."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    agent = TuiAgent(
        model=_make_tc_model(
            [
                ("第一轮完成", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
                ("第二轮完成", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
            ]
        ),
        env=LocalEnvironment(),
        **config,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("第一行")
            await pilot.press("ctrl+j")
            chat_input.insert("第二行")
            assert "\n" in chat_input.text
            assert agent.n_calls == 0

            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and agent.n_calls == 1, pilot)

            chat_input.insert("继续下一轮")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and agent.n_calls == 2, pilot)
            assert len(list(app.query(ToolCallCard))) == 0

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert agent.n_calls == 2
    assert any(m.get("content") == "第一行\n第二行" for m in agent.messages)
    assert any(m.get("content") == "继续下一轮" for m in agent.messages)
    tool_msgs = [m for m in agent.messages if m.get("role") == "tool"]
    assert len(tool_msgs) >= 2
    assert all(m.get("extra", {}).get("returncode") == 0 for m in tool_msgs)
    assert all("action was not executed" not in str(m.get("content", "")) for m in tool_msgs)


def test_chat_yaml_resolves_tui_agent():
    """Verify chat.yaml resolves to TuiAgent via get_agent."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))
    agent = get_agent(_make_tc_model([]), LocalEnvironment(), config["agent"])
    assert isinstance(agent, TuiAgent)


def test_tui_empty_submission_auto_retries():
    """Verify empty assistant text + empty submission triggers automatic retry and renders final reply."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    agent = TuiAgent(
        model=_make_tc_model(
            [
                ("", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
                ("这是补上的完整最终回答", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
            ]
        ),
        env=LocalEnvironment(),
        **config,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("你好")
            await pilot.press("enter")

            await _wait_until(lambda: not app._busy and agent.n_calls == 2, pilot)
            assert len(list(app.query(Markdown))) >= 1

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert agent.n_calls == 2
    assert any(m.get("extra", {}).get("interrupt_type") == "EmptySubmissionRetry" for m in agent.messages)


def test_tui_lazy_model_resolves_in_background():
    """Verify LazyModel exposes model_name immediately and resolves to the real model in background."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    lazy = LazyModel(
        {"model_name": "test/lazy"},
        loader=lambda cfg: _make_tc_model([("懒加载成功", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}])]),
    )
    assert lazy.config.model_name == "test/lazy"

    agent = TuiAgent(model=lazy, env=LocalEnvironment(), **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("hi")
            await pilot.press("enter")

            await _wait_until(lambda: not app._busy and agent.n_calls == 1, pilot)
            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert isinstance(agent.model, DeterministicToolcallModel)
    assert agent.n_calls == 1


def test_tui_scroll_lock_and_jump_to_bottom_button():
    """Verify scrolling up locks viewport during new tool output and jump-bottom restores follow mode."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    agent = TuiAgent(model=_make_tc_model([]), env=LocalEnvironment(), **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 30)) as pilot:
            scroll = app.query_one("#chat-scroll", ChatScroll)
            jump_bar = app.query_one("#jump-bar", Horizontal)
            jump_btn = app.query_one("#jump-bottom", Button)

            for i in range(25):
                app.add_user_message(f"历史消息 {i}")
            await pilot.pause()

            assert scroll.max_scroll_y > 10
            assert not jump_bar.has_class("visible")

            scroll.scroll_to(y=0, animate=False)
            await pilot.pause()
            assert app._auto_scroll is False
            assert jump_bar.has_class("visible")
            assert scroll.scroll_y == 0

            card = app.add_tool_card("echo hi")
            app.update_tool_card(card, returncode=0, output="hi")
            await pilot.pause()
            assert scroll.scroll_y == 0
            assert jump_btn.has_class("has-new")
            assert "有新输出" in str(jump_btn.label)

            await pilot.click("#jump-bottom")
            await pilot.pause()
            assert scroll.is_vertical_scroll_end
            assert app._auto_scroll is True
            assert not jump_bar.has_class("visible")
            assert app.focused is app.query_one("#chat-input", ChatInput)

    asyncio.run(scenario())


def test_tui_multi_tool_cards_and_readonly_confirm(tmp_path):
    """Verify read_file/edit_file render Read/Edit cards and read_file skips confirmation in confirm mode."""
    target = tmp_path / "demo.txt"
    target.write_text("hello world\n", encoding="utf-8")

    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)
    config["mode"] = "confirm"

    outputs = [
        make_toolcall_output(
            "读取文件",
            [{"id": "c1", "type": "function", "function": {"name": "read_file", "arguments": '{"path": "demo.txt"}'}}],
            [{"tool_name": "read_file", "args": {"path": "demo.txt"}, "tool_call_id": "c1"}],
        ),
        make_toolcall_output(
            "修改文件",
            [
                {
                    "id": "c2",
                    "type": "function",
                    "function": {
                        "name": "edit_file",
                        "arguments": '{"path": "demo.txt", "old_str": "world", "new_str": "mini"}',
                    },
                }
            ],
            [
                {
                    "tool_name": "edit_file",
                    "args": {"path": "demo.txt", "old_str": "world", "new_str": "mini"},
                    "tool_call_id": "c2",
                }
            ],
        ),
        make_toolcall_output(
            "已修改完成",
            [
                {
                    "id": "c3",
                    "type": "function",
                    "function": {"name": "bash", "arguments": '{"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"}'},
                }
            ],
            [{"tool_name": "bash", "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT", "tool_call_id": "c3"}],
        ),
    ]

    agent = TuiAgent(
        model=DeterministicToolcallModel(outputs=outputs),
        env=LocalEnvironment(cwd=str(tmp_path)),
        **config,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("把 demo.txt 里的 world 改成 mini")
            await pilot.press("enter")

            # read_file is read-only so it runs automatically; edit_file triggers confirm-bar
            await _wait_until(lambda: app._awaiting_confirm, pilot)
            cards = list(app.query(ToolCallCard))
            assert len(cards) == 2
            assert cards[0].tool_label == "Read"
            assert "📄" in str(cards[0].title)
            assert cards[0].has_class("success")
            assert cards[1].tool_label == "Edit"
            assert "✏️" in str(cards[1].title)

            await pilot.click("#confirm-yes")
            await _wait_until(lambda: not app._busy and agent.n_calls == 3, pilot)

            cards = list(app.query(ToolCallCard))
            assert len(cards) == 2
            assert cards[1].has_class("success")
            assert "+hello mini" in cards[1].output_text

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert target.read_text(encoding="utf-8") == "hello mini\n"
    assert create_tool_registry(config["tools"]).get("ocr_file") is not None


def test_tui_streaming_thinking_and_content():
    """Verify streaming model renders collapsible ThinkingCard and non-duplicated Markdown."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    class _StreamingModel(DeterministicToolcallModel):
        supports_streaming = True

        def query(self, messages, **kwargs):
            on_stream_event = kwargs.pop("on_stream_event", None)
            if on_stream_event is not None:
                on_stream_event("reasoning", "先分析需求，")
                on_stream_event("reasoning", "再准备结束。")
                on_stream_event("content", "你好，")
                on_stream_event("content", "流式输出正常！")
            msg = super().query(messages, **kwargs)
            msg = dict(msg)
            msg["reasoning_content"] = "先分析需求，再准备结束。"
            return msg

    model = _StreamingModel(
        outputs=_make_tc_model(
            [("你好，流式输出正常！", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}])]
        ).config.outputs
    )
    agent = TuiAgent(model=model, env=LocalEnvironment(), **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("测试流式思考")
            await pilot.press("enter")

            await _wait_until(lambda: not app._busy and agent.n_calls == 1, pilot)
            thinking_cards = list(app.query(ThinkingCard))
            assert len(thinking_cards) == 1
            assert thinking_cards[0].collapsed is True
            assert "先分析需求，再准备结束。" in thinking_cards[0].thinking_text
            assert "💭" in str(thinking_cards[0].title)

            # Click ThinkingCard title to expand
            title_widget = app.query_one("ThinkingCard CollapsibleTitle")
            await pilot.click(title_widget)
            await pilot.pause()
            assert thinking_cards[0].collapsed is False

            # Assistant Markdown mounted exactly once (no duplicate from add_messages)
            capsules = list(app.query(".assistant-capsule"))
            assert len(capsules) == 1
            assert len(list(capsules[0].query(".assistant-header"))) == 1
            assert len(list(app.query(Markdown))) == 1

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert agent.n_calls == 1


def test_tui_uniform_spacing_and_capsules():
    """Verify 3A 1-row uniform spacing across user capsule, thinking/tool rows, and assistant capsules."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    agent = TuiAgent(model=_make_tc_model([]), env=LocalEnvironment(), **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            app.add_user_message("测试一下 3A 等距和胶囊")
            t_card = app.add_thinking_card()
            app.update_thinking_card(t_card, "先思考一下", finished=True)
            app.add_assistant_message("中间过程输出段落一。\n\n- 列表项 A\n- 列表项 B")
            tool_card = app.add_tool_card("echo ok")
            app.update_tool_card(tool_card, returncode=0, output="ok")
            capsule, md = app.start_assistant_stream()
            await pilot.pause()
            app.update_assistant_stream(md, "最终回复段落。")
            await _wait_until(
                lambda: (
                    len(list(app.query(".assistant-capsule"))) == 2
                    and all(
                        len(list(c.query(Markdown))) == 1 and len(list(c.query_one(Markdown).children)) >= 1
                        for c in app.query(".assistant-capsule")
                    )
                ),
                pilot,
            )
            await pilot.pause()

            capsules = list(app.query(".assistant-capsule"))
            assert len(capsules) == 2
            for cap in capsules:
                assert len(list(cap.query(".assistant-header"))) == 1
                md_widget = cap.query_one(Markdown)
                blocks = list(md_widget.children)
                assert len(blocks) >= 1
                assert blocks[-1].styles.margin.bottom == 0

            scroll = app.query_one("#chat-scroll", ChatScroll)
            ordered = [w for w in scroll.children if w.id != "status-line"]
            assert len(ordered) == 5
            for prev, nxt in zip(ordered, ordered[1:]):
                gap = nxt.region.y - (prev.region.y + prev.region.height)
                assert gap == 1, f"Expected 1-row gap between {prev} and {nxt}, got {gap}"

            app.query_one("#chat-input", ChatInput).insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_provider_modal_and_quick_switch(tmp_path, monkeypatch):
    """Verify /provider modal saves custom provider + hot-swaps model, and /model quick-switches."""
    from types import SimpleNamespace

    from textual.widgets import Input

    from minisweagent.agents.tui import ProviderModal
    from minisweagent.config.providers import load_settings

    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))

    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    created_configs: list[dict] = []

    def fake_factory(model_cfg: dict):
        created_configs.append(model_cfg)
        m = _make_tc_model([])
        m.config = SimpleNamespace(model_name=model_cfg["model_name"], provider_id=model_cfg.get("provider_id", ""))
        return m

    agent = TuiAgent(
        model=_make_tc_model([]),
        env=LocalEnvironment(),
        model_factory=fake_factory,
        **config,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("/provider")
            await pilot.press("enter")
            await _wait_until(lambda: isinstance(app.screen, ProviderModal), pilot)

            modal = app.screen
            modal._load_selection("__custom__")
            await pilot.pause()
            modal.query_one("#prov-id", Input).value = "custom-gw"
            modal.query_one("#prov-name", Input).value = "Custom Gateway"
            modal.query_one("#prov-base-url", Input).value = "http://127.0.0.1:3425/v1"
            modal.query_one("#prov-api-key", Input).value = "sk-custom"
            modal.query_one("#prov-model", Input).value = "deepseek-chat"
            await pilot.click("#provider-apply")
            await _wait_until(lambda: not isinstance(app.screen, ProviderModal), pilot)

            settings = load_settings(settings_path)
            assert settings.active_provider == "custom-gw"
            assert settings.providers["custom-gw"].base_url == "http://127.0.0.1:3425/v1"
            assert agent.model.config.model_name == "openai/deepseek-chat"
            assert "custom-gw / openai/deepseek-chat" in str(app.query_one("#top-bar").render())

            chat_input.insert("/model deepseek-reasoner")
            await pilot.press("enter")
            await _wait_until(lambda: agent.model.config.model_name == "openai/deepseek-reasoner", pilot)

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert len(created_configs) == 2


def test_tui_tools_modal_and_hint_bar(tmp_path, monkeypatch):
    """Verify /tools modal, /provider -> ToolsModal jump, Shift+Enter newline, and non-duplicate hint bar."""
    from textual.widgets import Input, Static

    from minisweagent.agents.tui import ProviderModal, ToolsModal
    from minisweagent.config.providers import resolve_deepseek_tools_api_key, resolve_deepseek_tools_base_url

    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)

    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    agent = TuiAgent(model=_make_tc_model([]), env=LocalEnvironment(), **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            hint_text = str(app.query_one("#hint-bar", Static).render())
            assert "Shift+Enter 换行" in hint_text
            assert "/tools" in hint_text
            assert "Ctrl+J 换行" not in (chat_input.placeholder or "")

            chat_input.insert("line1")
            await pilot.press("shift+enter")
            chat_input.insert("line2")
            assert "\n" in chat_input.text
            chat_input.clear()

            # Open /tools directly and save DeepSeek Tools API config
            chat_input.insert("/tools")
            await pilot.press("enter")
            await _wait_until(lambda: isinstance(app.screen, ToolsModal), pilot)

            app.screen.query_one("#tools-ds-key", Input).value = "sk-tui-tools"
            app.screen.query_one("#tools-ds-url", Input).value = "https://ds.example.com/"
            await pilot.click("#tools-save")
            await _wait_until(lambda: not isinstance(app.screen, ToolsModal), pilot)

            assert resolve_deepseek_tools_api_key() == ("sk-tui-tools", "tools.deepseek")
            assert resolve_deepseek_tools_base_url() == "https://ds.example.com"

            # Jump from /provider -> ToolsModal
            chat_input.insert("/provider")
            await pilot.press("enter")
            await _wait_until(lambda: isinstance(app.screen, ProviderModal), pilot)
            await pilot.click("#provider-open-tools")
            await _wait_until(lambda: isinstance(app.screen, ToolsModal), pilot)
            await pilot.click("#tools-cancel")
            await _wait_until(lambda: not isinstance(app.screen, ToolsModal), pilot)

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_first_run_auto_opens_provider_modal(tmp_path, monkeypatch):
    """Verify unconfigured LazyModel opens ProviderModal automatically on mount and recovers after save."""
    from types import SimpleNamespace

    from textual.widgets import Input

    from minisweagent.agents.tui import ProviderModal

    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.delenv("MSWEA_MODEL_NAME", raising=False)

    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    lazy = LazyModel({})
    assert lazy._unconfigured is True

    def fake_factory(model_cfg: dict):
        m = _make_tc_model([])
        m.config = SimpleNamespace(model_name=model_cfg["model_name"], provider_id=model_cfg.get("provider_id", ""))
        return m

    agent = TuiAgent(model=lazy, env=LocalEnvironment(), model_factory=fake_factory, **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_until(lambda: isinstance(app.screen, ProviderModal), pilot)
            modal = app.screen
            modal._load_selection("__custom__")
            await pilot.pause()
            modal.query_one("#prov-id", Input).value = "first-run"
            modal.query_one("#prov-name", Input).value = "First Run"
            modal.query_one("#prov-base-url", Input).value = "http://127.0.0.1:3425/v1"
            modal.query_one("#prov-api-key", Input).value = "sk-first"
            modal.query_one("#prov-model", Input).value = "deepseek-chat"
            await pilot.click("#provider-apply")
            await _wait_until(lambda: not isinstance(app.screen, ProviderModal), pilot)

            assert getattr(agent.model, "_unconfigured", False) is False
            assert agent.model.config.model_name == "openai/deepseek-chat"

            app.query_one("#chat-input", ChatInput).insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_yolo_does_not_confirm_and_shows_context_usage(tmp_path):
    """Verify yolo mode runs without forced confirmation and bottom bar displays live context usage."""
    script = tmp_path / "uninstall_mini.py"
    script.write_text("print('uv tool uninstall better-mini-swe-agent')\n", encoding="utf-8")

    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)
    assert config["mode"] == "yolo"

    agent = TuiAgent(
        model=_make_tc_model(
            [
                ("直接执行", [{"command": f"echo ok && echo {script.name}"}]),
                ("完成", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
            ]
        ),
        env=LocalEnvironment(cwd=str(tmp_path)),
        **config,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            ctx_widget = app.query_one("#context-usage")
            assert "上下文" in str(ctx_widget.render())
            assert "%" in str(ctx_widget.render())

            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("在 yolo 模式执行命令")
            await pilot.press("enter")

            await _wait_until(lambda: not app._busy and agent.n_calls == 2, pilot)
            assert app._awaiting_confirm is False
            assert "上下文" in str(ctx_widget.render())

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_worker_recovers_after_error_and_supports_compact_new():
    """Verify worker survives a turn exception, and /compact & /new commands work cleanly."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))["agent"]
    config.pop("agent_class", None)

    class _FailFirstModel(DeterministicToolcallModel):
        _failed = False

        def query(self, messages, **kwargs):
            if not self._failed:
                self._failed = True
                raise RuntimeError("simulated stream disconnect")
            return super().query(messages, **kwargs)

    model = _FailFirstModel(
        outputs=_make_tc_model(
            [
                ("恢复后正常回答", [{"command": "echo 'COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT'"}]),
            ]
        ).config.outputs
    )
    agent = TuiAgent(model=model, env=LocalEnvironment(), **config)
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("第一轮触发报错")
            await pilot.press("enter")

            await _wait_until(lambda: not app._busy and len(list(app.query(".error-note"))) >= 1, pilot)

            # Worker must still be alive for second turn!
            chat_input.insert("第二轮恢复")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and agent.n_calls == 2, pilot)

            chat_input.insert("/compact")
            await pilot.press("enter")
            await pilot.pause()

            chat_input.insert("/new")
            await pilot.press("enter")
            await pilot.pause()
            assert agent.messages == []

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())



def test_tui_busy_steering_and_escape_interrupt(tmp_path):
    import time
    from types import SimpleNamespace

    from minisweagent.environments.local import LocalEnvironment
    from minisweagent.exceptions import UserInterruption
    from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

    class SteeringModel:
        supports_streaming = True

        def __init__(self):
            self.config = SimpleNamespace(model_name="steer-model", provider_id="p", context_window=0)
            self.calls = 0

        def query(self, messages, on_stream_event=None, cancel_event=None, **kwargs):
            self.calls += 1
            if self.calls == 1:
                for _ in range(100):
                    if cancel_event is not None and cancel_event.is_set():
                        raise UserInterruption({"role": "user", "content": "x", "extra": {"interrupt_type": "UserCancel"}})
                    time.sleep(0.02)
            return {
                "role": "assistant",
                "content": "已按新指令完成",
                "extra": {
                    "actions": [
                        {
                            "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
                            "tool_name": "bash",
                            "tool_call_id": f"tc_{self.calls}",
                            "args": {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"},
                        }
                    ],
                    "cost": 0.0,
                },
            }

        def format_message(self, **kwargs):
            return kwargs

        def get_template_vars(self, **kwargs):
            return {"model_name": "steer-model"}

        def serialize(self):
            return {"info": {"config": {"model": {"model_name": "steer-model"}}}}

        def format_observation_messages(self, message, outputs, template_vars=None):
            return format_toolcall_observation_messages(
                actions=message.get("extra", {}).get("actions", []),
                outputs=outputs,
                observation_template="{{ output.output }}",
                template_vars=template_vars,
            )

    agent = TuiAgent(
        model=SteeringModel(),
        env=LocalEnvironment(cwd=str(tmp_path)),
        system_template="sys",
        instance_template="{{task}}",
        mode="yolo",
        confirm_exit=True,
        cost_limit=0.0,
        step_limit=0,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.insert("先做旧任务")
            await pilot.press("enter")
            await _wait_until(lambda: app._busy, pilot)

            chat_input.insert("立刻改做新任务")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and agent.model.calls >= 2, pilot)

            assert any(
                m.get("extra", {}).get("interrupt_type") == "UserSteer"
                and "立刻改做新任务" in m.get("content", "")
                for m in agent.messages
            )

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_ctrl_c_and_escape_interrupt_from_focused_chat_input(tmp_path):
    import time
    from types import SimpleNamespace

    from minisweagent.environments.local import LocalEnvironment
    from minisweagent.exceptions import UserInterruption
    from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

    class BlockingModel:
        supports_streaming = True

        def __init__(self):
            self.config = SimpleNamespace(model_name="block-model", provider_id="p", context_window=0)
            self.calls = 0

        def query(self, messages, on_stream_event=None, cancel_event=None, **kwargs):
            self.calls += 1
            if self.calls <= 2:
                for _ in range(150):
                    if cancel_event is not None and cancel_event.is_set():
                        raise UserInterruption({"role": "user", "content": "x", "extra": {"interrupt_type": "UserCancel"}})
                    time.sleep(0.02)
            return {
                "role": "assistant",
                "content": "恢复后完成",
                "extra": {
                    "actions": [
                        {
                            "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
                            "tool_name": "bash",
                            "tool_call_id": f"tc_{self.calls}",
                            "args": {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"},
                        }
                    ],
                    "cost": 0.0,
                },
            }

        def format_message(self, **kwargs):
            return kwargs

        def get_template_vars(self, **kwargs):
            return {"model_name": "block-model"}

        def serialize(self):
            return {"info": {"config": {"model": {"model_name": "block-model"}}}}

        def format_observation_messages(self, message, outputs, template_vars=None):
            return format_toolcall_observation_messages(
                actions=message.get("extra", {}).get("actions", []),
                outputs=outputs,
                observation_template="{{ output.output }}",
                template_vars=template_vars,
            )

    agent = TuiAgent(
        model=BlockingModel(),
        env=LocalEnvironment(cwd=str(tmp_path)),
        system_template="sys",
        instance_template="{{task}}",
        mode="yolo",
        confirm_exit=True,
        cost_limit=0.0,
        step_limit=0,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            chat_input.focus()

            # 1. Focused ChatInput + Ctrl+C interrupts without exiting TUI
            chat_input.insert("任务一")
            await pilot.press("enter")
            await _wait_until(lambda: app._busy, pilot)
            await pilot.press("ctrl+c")
            await _wait_until(lambda: not app._busy, pilot)
            assert app.is_running

            # 2. Focused ChatInput + Escape interrupts without exiting TUI
            chat_input.insert("任务二")
            await pilot.press("enter")
            await _wait_until(lambda: app._busy, pilot)
            await pilot.press("escape")
            await _wait_until(lambda: not app._busy, pilot)
            assert app.is_running

            # 3. Third task completes normally
            chat_input.insert("任务三")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and agent.model.calls == 3, pilot)

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_models_command_and_provider_modal_magpie_select(tmp_path, monkeypatch):
    import json
    from unittest.mock import patch

    from textual.widgets import Input, Select

    from minisweagent.agents.tui import ProviderModal
    from minisweagent.environments.local import LocalEnvironment

    settings_path = tmp_path / "settings.json"
    magpie_dir = tmp_path / "magpie"
    magpie_dir.mkdir()
    (magpie_dir / "gateway.json").write_text(json.dumps({"addr": "127.0.0.1:3477"}), encoding="utf-8")
    (magpie_dir / "providers.json").write_text(
        json.dumps(
            {
                "providers": [
                    {
                        "id": "deepseek",
                        "name": "DeepSeek",
                        "key": "sk-tui-magpie",
                        "keyProtocol": "chat",
                        "chat": "https://api.deepseek.com/v1",
                        "models": ["deepseek-flash", "deepseek-v4-pro"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))
    monkeypatch.setenv("MAGPIE_CONFIG_DIR", str(magpie_dir))

    with patch("minisweagent.config.magpie.urllib.request.urlopen", side_effect=OSError("offline")):
        agent = TuiAgent(
            model=LazyModel({}, loader=lambda cfg: _DummyModel(cfg)),
            env=LocalEnvironment(cwd=str(tmp_path)),
            system_template="sys",
            instance_template="{{task}}",
            mode="yolo",
            confirm_exit=True,
            cost_limit=0.0,
            step_limit=0,
        )
        assert getattr(agent.model, "_unconfigured", False) is False

        app = MiniTuiApp(agent=agent)
        agent._app = app

        async def scenario():
            async with app.run_test(size=(120, 40)) as pilot:
                chat_input = app.query_one("#chat-input", ChatInput)
                chat_input.insert("/models")
                await pilot.press("enter")
                await pilot.pause()
                notes = [str(w.render()) for w in app.query(".system-note")]
                assert any("deepseek/deepseek-flash" in n for n in notes)

                chat_input.insert("/provider")
                await pilot.press("enter")
                await pilot.pause()
                assert isinstance(app.screen, ProviderModal)
                app.screen._load_selection("magpie:deepseek")
                await pilot.pause()
                sel = app.screen.query_one("#prov-model-select", Select)
                assert sel.display is True
                sel.value = "deepseek-v4-pro"
                await pilot.pause()
                assert app.screen.query_one("#prov-model", Input).value == "deepseek-v4-pro"
                await pilot.press("escape")
                await pilot.pause()

                chat_input.insert("/exit")
                await pilot.press("enter")
                await pilot.pause()

        asyncio.run(scenario())


def test_tui_effort_command_hot_switch_and_top_bar(tmp_path, monkeypatch):
    from types import SimpleNamespace

    from textual.widgets import Static

    from minisweagent.environments.local import LocalEnvironment

    class DummyEffortModel:
        def __init__(self):
            self.config = SimpleNamespace(model_name="m", provider_id="p", reasoning_effort="high")

        def get_template_vars(self, **kwargs):
            return {"model_name": "m"}

        def serialize(self):
            return {"info": {"config": {"model": {"model_name": "m"}}}}

    settings_path = tmp_path / "settings.json"
    monkeypatch.setenv("MSWEA_SETTINGS_PATH", str(settings_path))

    agent = TuiAgent(
        model=DummyEffortModel(),
        env=LocalEnvironment(cwd=str(tmp_path)),
        system_template="sys",
        instance_template="{{task}}",
        mode="yolo",
        confirm_exit=True,
        cost_limit=0.0,
        step_limit=0,
    )
    agent.model.config.reasoning_effort = "high"
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            top_bar = app.query_one("#top-bar", Static)
            assert "🧠 high" in str(top_bar.render())

            chat_input.insert("/effort max")
            await pilot.press("enter")
            await pilot.pause()
            assert agent.model.config.reasoning_effort == "max"
            assert "🧠 max" in str(top_bar.render())

            chat_input.insert("/effort off")
            await pilot.press("enter")
            await pilot.pause()
            assert agent.model.config.reasoning_effort == "off"
            assert "🧠 off" in str(top_bar.render())

            chat_input.insert("/effort invalid")
            await pilot.press("enter")
            await pilot.pause()
            assert len(list(app.query(".error-note"))) >= 1

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_image_paste_command_and_read_file_vision_flow(tmp_path):
    import base64
    import json
    from types import SimpleNamespace

    from textual import events
    from textual.widgets import Static

    from minisweagent.environments.local import LocalEnvironment
    from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
    )
    img1 = tmp_path / "pasted.png"
    img2 = tmp_path / "tool_img.png"
    img1.write_bytes(png_bytes)
    img2.write_bytes(png_bytes)

    class VisionModel:
        supports_streaming = True

        def __init__(self):
            self.config = SimpleNamespace(model_name="vision-model", provider_id="p", context_window=0, reasoning_effort="high")
            self.seen_messages = []
            self.calls = 0

        def query(self, messages, on_stream_event=None, cancel_event=None, **kwargs):
            self.calls += 1
            self.seen_messages.append([dict(m) for m in messages])
            if self.calls == 1:
                return {
                    "role": "assistant",
                    "content": "读取工具图片",
                    "extra": {
                        "actions": [
                            {"tool_name": "read_file", "tool_call_id": "rf_1", "args": {"path": "tool_img.png"}}
                        ],
                        "cost": 0.0,
                    },
                }
            return {
                "role": "assistant",
                "content": "两张图都看到了",
                "extra": {
                    "actions": [
                        {
                            "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
                            "tool_name": "bash",
                            "tool_call_id": "done_1",
                            "args": {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"},
                        }
                    ],
                    "cost": 0.0,
                },
            }

        def format_message(self, **kwargs):
            return kwargs

        def get_template_vars(self, **kwargs):
            return {"model_name": "vision-model"}

        def serialize(self):
            return {"info": {"config": {"model": {"model_name": "vision-model"}}}}

        def format_observation_messages(self, message, outputs, template_vars=None):
            return format_toolcall_observation_messages(
                actions=message.get("extra", {}).get("actions", []),
                outputs=outputs,
                observation_template="{{ output.output }}",
                template_vars=template_vars,
            )

    model = VisionModel()
    traj_path = tmp_path / "traj.json"
    agent = TuiAgent(
        model=model,
        env=LocalEnvironment(cwd=str(tmp_path)),
        system_template="sys",
        instance_template="{{task}}",
        tools=["bash", "read_file"],
        mode="yolo",
        confirm_exit=True,
        cost_limit=0.0,
        step_limit=0,
        output_path=traj_path,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            image_bar = app.query_one("#image-bar", Static)

            # 1. Paste image path -> attaches to #image-bar, then /clearimg clears it
            chat_input.post_message(events.Paste(str(img1)))
            await pilot.pause()
            assert "pasted.png" in str(image_bar.render())
            chat_input.insert("/clearimg")
            await pilot.press("enter")
            await pilot.pause()
            assert "pasted.png" not in str(image_bar.render())

            # 2. Paste again + send question -> model sees user multimodal image_url,
            #    then calls read_file("tool_img.png") -> model sees second image_url
            chat_input.post_message(events.Paste(str(img1)))
            await pilot.pause()
            chat_input.insert("这张图是什么？")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and model.calls >= 2, pilot)

            first_user = model.seen_messages[0][1]
            assert isinstance(first_user["content"], list)
            assert first_user["content"][1]["type"] == "image_url"

            second_turn_msgs = model.seen_messages[1]
            assert any(
                m.get("role") == "user"
                and isinstance(m.get("content"), list)
                and any(p.get("type") == "image_url" for p in m["content"])
                for m in second_turn_msgs[2:]
            )
            assert traj_path.is_file()
            saved = json.loads(traj_path.read_text(encoding="utf-8"))
            assert saved["messages"]

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_new_session_injects_system_prompt_without_stale_tool_msg(tmp_path):
    from types import SimpleNamespace

    from minisweagent.environments.local import LocalEnvironment
    from minisweagent.models.utils.actions_toolcall import format_toolcall_observation_messages

    class NewSessionModel:
        supports_streaming = True

        def __init__(self):
            self.config = SimpleNamespace(model_name="m", provider_id="p", context_window=0, reasoning_effort="high")
            self.seen_messages = []
            self.calls = 0

        def query(self, messages, on_stream_event=None, cancel_event=None, **kwargs):
            self.calls += 1
            self.seen_messages.append([dict(m) for m in messages])
            return {
                "role": "assistant",
                "content": f"第{self.calls}轮完成",
                "extra": {
                    "actions": [
                        {
                            "command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT",
                            "tool_name": "bash",
                            "tool_call_id": f"tc_{self.calls}",
                            "args": {"command": "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"},
                        }
                    ],
                    "cost": 0.0,
                },
            }

        def format_message(self, **kwargs):
            return kwargs

        def get_template_vars(self, **kwargs):
            return {"model_name": "m"}

        def serialize(self):
            return {"info": {"config": {"model": {"model_name": "m"}}}}

        def format_observation_messages(self, message, outputs, template_vars=None):
            return format_toolcall_observation_messages(
                actions=message.get("extra", {}).get("actions", []),
                outputs=outputs,
                observation_template="{{ output.output }}",
                template_vars=template_vars,
            )

    model = NewSessionModel()
    agent = TuiAgent(
        model=model,
        env=LocalEnvironment(cwd=str(tmp_path)),
        system_template="SYS_PROMPT_CHECK",
        instance_template="{{task}}",
        mode="yolo",
        confirm_exit=True,
        cost_limit=0.0,
        step_limit=0,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)

            chat_input.insert("旧会话问题")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and model.calls == 1, pilot)

            chat_input.insert("/new")
            await pilot.press("enter")
            await pilot.pause()
            assert agent.messages == []

            chat_input.insert("新会话第一个问题")
            await pilot.press("enter")
            await _wait_until(lambda: not app._busy and model.calls == 2, pilot)

            turn2_msgs = model.seen_messages[1]
            assert [m.get("role") for m in turn2_msgs] == ["system", "user"]
            assert turn2_msgs[0]["content"] == "SYS_PROMPT_CHECK"
            assert turn2_msgs[1]["content"] == "新会话第一个问题"

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())


def test_tui_image_paste_alt_v_empty_paste_and_finder_filename(tmp_path):
    import base64
    from types import SimpleNamespace
    from unittest.mock import patch

    from textual import events
    from textual.widgets import Static

    from minisweagent.environments.local import LocalEnvironment
    from minisweagent.utils.images import AttachedImage

    class PasteTestModel:
        def __init__(self):
            self.config = SimpleNamespace(model_name="m", provider_id="p", context_window=0, reasoning_effort="high")

        def get_template_vars(self, **kwargs):
            return {"model_name": "m"}

        def serialize(self):
            return {"info": {"config": {"model": {"model_name": "m"}}}}

    png_bytes = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8DwHwAFBQIAX8jx0gAAAABJRU5ErkJggg=="
    )
    fake_img = AttachedImage(
        name="clip.png",
        mime_type="image/png",
        data_url="data:image/png;base64," + base64.b64encode(png_bytes).decode("ascii"),
        size_bytes=len(png_bytes),
    )

    agent = TuiAgent(
        model=PasteTestModel(),
        env=LocalEnvironment(cwd=str(tmp_path)),
        system_template="sys",
        instance_template="{{task}}",
        mode="yolo",
        confirm_exit=True,
        cost_limit=0.0,
        step_limit=0,
    )
    app = MiniTuiApp(agent=agent)
    agent._app = app

    async def scenario():
        async with app.run_test(size=(120, 40)) as pilot:
            chat_input = app.query_one("#chat-input", ChatInput)
            image_bar = app.query_one("#image-bar", Static)

            with patch("minisweagent.agents.tui.read_clipboard_image", return_value=fake_img):
                # 1. Empty Paste (Windows Terminal Ctrl+V with image only)
                chat_input.post_message(events.Paste(""))
                await pilot.pause()
                assert "clip.png" in str(image_bar.render())
                app._clear_pending_images()

                # 2. Finder bare filename Paste (macOS Cmd+V)
                chat_input.post_message(events.Paste("shot.png"))
                await pilot.pause()
                assert "clip.png" in str(image_bar.render())
                assert chat_input.text == ""
                app._clear_pending_images()

                # 3. Alt+V shortcut attaches clipboard image
                await pilot.press("alt+v")
                await pilot.pause()
                assert "clip.png" in str(image_bar.render())
                app._clear_pending_images()

            # 4. Alt+V with no image on clipboard posts helpful note
            with patch("minisweagent.agents.tui.read_clipboard_image", return_value=None):
                await pilot.press("alt+v")
                await pilot.pause()
                notes = [str(w.render()) for w in app.query(".system-note")]
                assert any("剪贴板中未检测到图片" in n for n in notes)

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())

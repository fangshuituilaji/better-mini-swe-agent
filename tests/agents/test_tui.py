"""Headless Textual UI tests for TuiAgent and MiniTuiApp."""

import asyncio
from pathlib import Path

import yaml

from minisweagent.agents import get_agent
from minisweagent.agents.tui import ChatInput, MiniTuiApp, ToolCallCard, TuiAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.exceptions import FormatError
from minisweagent.models.test_models import DeterministicToolcallModel, make_toolcall_output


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

            await _wait_until(lambda: not app._busy and len(app.query(ToolCallCard)) == 3, pilot)
            cards = list(app.query(ToolCallCard))
            assert len(cards) == 3
            assert all(c.collapsed for c in cards)

            assert cards[0].has_class("success")
            assert "[#4ade80]●[/]" in str(cards[0].title)
            assert "1 行" in str(cards[0].title)
            assert cards[1].has_class("error")
            assert "[#f87171]●[/]" in str(cards[1].title)
            assert cards[2].has_class("success")
            assert "[#4ade80]●[/]" in str(cards[2].title)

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

            chat_input.insert("/exit")
            await pilot.press("enter")
            await pilot.pause()

    asyncio.run(scenario())
    assert agent.n_calls == 2
    assert any(m.get("content") == "第一行\n第二行" for m in agent.messages)
    assert any(m.get("content") == "继续下一轮" for m in agent.messages)


def test_chat_yaml_resolves_tui_agent():
    """Verify chat.yaml resolves to TuiAgent via get_agent."""
    config = yaml.safe_load(Path("src/minisweagent/config/chat.yaml").read_text(encoding="utf-8"))
    agent = get_agent(_make_tc_model([]), LocalEnvironment(), config["agent"])
    assert isinstance(agent, TuiAgent)

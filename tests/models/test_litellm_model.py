from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

from minisweagent.exceptions import FormatError
from minisweagent.models.litellm_model import LitellmModel, LitellmModelConfig
from minisweagent.models.utils.actions_toolcall import BASH_TOOL


class TestLitellmModelConfig:
    def test_default_format_error_template(self):
        assert LitellmModelConfig(model_name="test").format_error_template == "{{ error }}"


def _mock_litellm_response(tool_calls):
    mock_response = MagicMock()
    mock_response.choices = [MagicMock()]
    mock_response.choices[0].message.tool_calls = tool_calls
    mock_response.choices[0].message.model_dump.return_value = {"role": "assistant", "content": None}
    mock_response.model_dump.return_value = {}
    return mock_response


class TestLitellmModel:
    @patch("minisweagent.models.litellm_model.litellm.completion")
    @patch("minisweagent.models.litellm_model.litellm.cost_calculator.completion_cost")
    def test_query_includes_bash_tool(self, mock_cost, mock_completion):
        tool_call = MagicMock()
        tool_call.function.name = "bash"
        tool_call.function.arguments = '{"command": "echo test"}'
        tool_call.id = "call_1"
        mock_completion.return_value = _mock_litellm_response([tool_call])
        mock_cost.return_value = 0.001

        model = LitellmModel(model_name="gpt-4")
        model.query([{"role": "user", "content": "test"}])

        mock_completion.assert_called_once()
        assert mock_completion.call_args.kwargs["tools"] == [BASH_TOOL]

    @patch("minisweagent.models.litellm_model.litellm.completion")
    @patch("minisweagent.models.litellm_model.litellm.cost_calculator.completion_cost")
    def test_parse_actions_valid_tool_call(self, mock_cost, mock_completion):
        tool_call = MagicMock()
        tool_call.function.name = "bash"
        tool_call.function.arguments = '{"command": "ls -la"}'
        tool_call.id = "call_abc"
        mock_completion.return_value = _mock_litellm_response([tool_call])
        mock_cost.return_value = 0.001

        model = LitellmModel(model_name="gpt-4")
        result = model.query([{"role": "user", "content": "list files"}])
        assert result["extra"]["actions"] == [{"command": "ls -la", "tool_call_id": "call_abc"}]

    @patch("minisweagent.models.litellm_model.litellm.completion")
    @patch("minisweagent.models.litellm_model.litellm.cost_calculator.completion_cost")
    def test_parse_actions_no_tool_calls_raises(self, mock_cost, mock_completion):
        mock_completion.return_value = _mock_litellm_response(None)
        mock_cost.return_value = 0.001

        model = LitellmModel(model_name="gpt-4")
        with pytest.raises(FormatError):
            model.query([{"role": "user", "content": "test"}])

    @patch("minisweagent.models.litellm_model.litellm.completion")
    @patch("minisweagent.models.litellm_model.litellm.cost_calculator.completion_cost")
    def test_finish_reason_threaded_into_format_error_template(self, mock_cost, mock_completion):
        """The response finish_reason is exposed to format_error_template via template_kwargs, so a
        config can report a max_tokens truncation instead of the misleading "no tool call" error."""
        response = _mock_litellm_response(None)
        response.choices[0].finish_reason = "length"
        mock_completion.return_value = response
        mock_cost.return_value = 0.001

        model = LitellmModel(
            model_name="gpt-4",
            format_error_template="{% if finish_reason == 'length' %}cut off{% else %}{{ error }}{% endif %}",
        )
        with pytest.raises(FormatError) as exc:
            model.query([{"role": "user", "content": "test"}])
        assert exc.value.messages[0]["content"] == "cut off"

    def test_format_observation_messages(self):
        model = LitellmModel(model_name="gpt-4", observation_template="{{ output.output }}")
        message = {"extra": {"actions": [{"command": "echo test", "tool_call_id": "call_1"}]}}
        outputs = [{"output": "test output", "returncode": 0}]
        result = model.format_observation_messages(message, outputs)
        assert len(result) == 1
        assert result[0]["role"] == "tool"
        assert result[0]["tool_call_id"] == "call_1"
        assert result[0]["content"] == "test output"

    def test_format_observation_messages_no_actions(self):
        model = LitellmModel(model_name="gpt-4")
        result = model.format_observation_messages({"extra": {}}, [])
        assert result == []

    def test_streaming_query_emits_reasoning_and_content(self):
        model = LitellmModel(model_name="gpt-4")
        chunks = [
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(reasoning_content="step 1 ", content=None))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(reasoning_content="step 2", content="Hi "))]),
            SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(reasoning_content=None, content="there"))]),
        ]
        built_msg = MagicMock()
        built_msg.tool_calls = [
            SimpleNamespace(id="c1", function=SimpleNamespace(name="bash", arguments='{"command": "echo ok"}'))
        ]
        built_msg.model_dump.return_value = {"role": "assistant", "content": "Hi there", "reasoning_content": "step 1 step 2"}
        built_resp = MagicMock()
        built_resp.choices = [SimpleNamespace(message=built_msg, finish_reason="tool_calls")]
        built_resp.model_dump.return_value = {"id": "r1"}

        events: list[tuple[str, str]] = []
        with (
            patch("litellm.completion", return_value=iter(chunks)) as mock_comp,
            patch("litellm.stream_chunk_builder", return_value=built_resp) as mock_builder,
            patch("litellm.cost_calculator.completion_cost", return_value=0.01),
        ):
            res = model.query(
                [{"role": "user", "content": "hi"}],
                on_stream_event=lambda kind, text: events.append((kind, text)),
            )

        assert mock_comp.call_args.kwargs["stream"] is True
        assert mock_comp.call_args.kwargs["stream_options"] == {"include_usage": True}
        assert mock_builder.called
        assert events == [
            ("reasoning", "step 1 "),
            ("reasoning", "step 2"),
            ("content", "Hi "),
            ("content", "there"),
        ]
        assert res["extra"]["actions"] == [{"command": "echo ok", "tool_call_id": "c1"}]


def test_litellm_model_streaming_downgrades_to_non_stream_and_records_usage(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import patch

    monkeypatch.setenv("MSWEA_MODEL_RETRY_STOP_AFTER_ATTEMPT", "4")
    model = LitellmModel(model_name="openai/gpt-4o", cost_tracking="ignore_errors")

    non_stream_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(
                    content="done",
                    tool_calls=[
                        SimpleNamespace(
                            id="c1",
                            function=SimpleNamespace(name="bash", arguments='{"command": "echo ok"}'),
                        )
                    ],
                    model_dump=lambda: {"role": "assistant", "content": "done"},
                ),
                finish_reason="tool_calls",
            )
        ],
        usage={"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15},
        model_dump=lambda mode="json": {"ok": True},
    )

    events: list[tuple[str, str]] = []
    calls: list[bool] = []

    def fake_completion(**kwargs):
        is_stream = bool(kwargs.get("stream"))
        calls.append(is_stream)
        if is_stream:
            raise RuntimeError("SSE proxy disconnected")
        return non_stream_resp

    with (
        patch("minisweagent.models.litellm_model.litellm.completion", side_effect=fake_completion),
        patch("time.sleep"),
    ):
        res = model.query(
            [{"role": "user", "content": "hi"}],
            on_stream_event=lambda k, d: events.append((k, d)),
        )

    assert calls == [True, True, False]
    assert ("reset", "") in events
    assert res["extra"]["usage"] == {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}


def test_litellm_model_cancel_event_stops_stream():
    import threading

    from minisweagent.exceptions import UserInterruption

    model = LitellmModel(model_name="openai/gpt-4o", cost_tracking="ignore_errors")
    cancel = threading.Event()
    closed = False

    class FakeStream:
        def __iter__(self):
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="hi"))])
            cancel.set()
            yield SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="more"))])

        def close(self):
            nonlocal closed
            closed = True

    with patch("minisweagent.models.litellm_model.litellm.completion", return_value=FakeStream()):
        try:
            model.query(
                [{"role": "user", "content": "hi"}],
                on_stream_event=lambda k, d: None,
                cancel_event=cancel,
            )
            raise AssertionError("Expected UserInterruption")
        except UserInterruption as e:
            assert e.messages[0]["extra"]["interrupt_type"] == "UserCancel"
    assert closed is True


def test_litellm_model_cancel_event_interrupts_blocking_ttfb():
    import threading
    import time

    from minisweagent.exceptions import UserInterruption

    model = LitellmModel(model_name="openai/gpt-4o", cost_tracking="ignore_errors")
    cancel = threading.Event()
    timer = threading.Timer(0.1, cancel.set)
    timer.start()

    def slow_completion(**kwargs):
        time.sleep(5)
        return SimpleNamespace(choices=[])

    try:
        with patch("minisweagent.models.litellm_model.litellm.completion", side_effect=slow_completion):
            start = time.monotonic()
            try:
                model.query(
                    [{"role": "user", "content": "hi"}],
                    on_stream_event=lambda k, d: None,
                    cancel_event=cancel,
                )
                raise AssertionError("Expected UserInterruption")
            except UserInterruption as e:
                elapsed = time.monotonic() - start
                assert elapsed < 1.0
                assert e.messages[0]["extra"]["interrupt_type"] == "UserCancel"
    finally:
        timer.cancel()


def test_reasoning_effort_defaults_to_high_and_handles_protocols_and_fallback():
    import litellm

    tc = SimpleNamespace(id="c1", function=SimpleNamespace(name="bash", arguments='{"command": "echo ok"}'))
    ok_resp = SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(tool_calls=[tc], model_dump=lambda: {"role": "assistant", "content": "ok"}),
                finish_reason="tool_calls",
            )
        ],
        usage=None,
        model_dump=lambda mode="json": {},
    )

    # 1. Default high on OpenAI/Magpie
    with patch("minisweagent.models.litellm_model.litellm.completion", return_value=ok_resp) as m_comp:
        LitellmModel(model_name="openai/deepseek/deepseek-flash", cost_tracking="ignore_errors").query(
            [{"role": "user", "content": "hi"}]
        )
    assert m_comp.call_args.kwargs["reasoning_effort"] == "high"

    # 2. Gemini maps max -> high
    with patch("minisweagent.models.litellm_model.litellm.completion", return_value=ok_resp) as m_comp:
        LitellmModel(model_name="gemini/gemini-2.5-pro", reasoning_effort="max", cost_tracking="ignore_errors").query(
            [{"role": "user", "content": "hi"}]
        )
    assert m_comp.call_args.kwargs["reasoning_effort"] == "high"

    # 3. Anthropic non-Claude uses extra_body.thinking so drop_params does not strip it
    with patch("minisweagent.models.litellm_model.litellm.completion", return_value=ok_resp) as m_comp:
        LitellmModel(model_name="anthropic/deepseek-v4.1-flash", reasoning_effort="high", cost_tracking="ignore_errors").query(
            [{"role": "user", "content": "hi"}]
        )
    assert "reasoning_effort" not in m_comp.call_args.kwargs
    assert m_comp.call_args.kwargs["extra_body"]["thinking"] == {"type": "enabled", "budget_tokens": 4096}

    # 4. off disables reasoning_effort
    with patch("minisweagent.models.litellm_model.litellm.completion", return_value=ok_resp) as m_comp:
        LitellmModel(model_name="openai/gpt-4o", reasoning_effort="off", cost_tracking="ignore_errors").query(
            [{"role": "user", "content": "hi"}]
        )
    assert "reasoning_effort" not in m_comp.call_args.kwargs

    # 5. Automatic fallback strips reasoning_effort on BadRequestError
    calls = []

    def fail_then_ok(**kwargs):
        calls.append(dict(kwargs))
        if "reasoning_effort" in kwargs:
            raise litellm.exceptions.BadRequestError(
                message="Unrecognized request argument: reasoning_effort",
                model="gpt-3.5-turbo",
                llm_provider="openai",
            )
        return ok_resp

    with patch("minisweagent.models.litellm_model.litellm.completion", side_effect=fail_then_ok):
        LitellmModel(model_name="openai/gpt-3.5-turbo", cost_tracking="ignore_errors").query(
            [{"role": "user", "content": "hi"}]
        )
    assert "reasoning_effort" in calls[0]
    assert "reasoning_effort" not in calls[1]

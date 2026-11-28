import json
import logging
import os
import queue
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import litellm
from pydantic import BaseModel

from minisweagent.exceptions import FormatError, UserInterruption
from minisweagent.models import GLOBAL_MODEL_STATS
from minisweagent.models.utils.actions_toolcall import (
    BASH_TOOL,
    format_toolcall_observation_messages,
    parse_toolcall_actions,
)
from minisweagent.models.utils.anthropic_utils import _reorder_anthropic_thinking_blocks
from minisweagent.models.utils.cache_control import set_cache_control
from minisweagent.models.utils.openai_multimodal import expand_multimodal_content
from minisweagent.models.utils.retry import retry

logger = logging.getLogger("litellm_model")


class LitellmModelConfig(BaseModel):
    model_name: str
    """Model name. Highly recommended to include the provider in the model name, e.g., `anthropic/claude-sonnet-4-5-20250929`."""
    model_kwargs: dict[str, Any] = {}
    """Additional arguments passed to the API."""
    litellm_model_registry: Path | str | None = os.getenv("LITELLM_MODEL_REGISTRY_PATH")
    """Model registry for cost tracking and model metadata. See the local model guide (https://mini-swe-agent.com/latest/models/local_models/) for more details."""
    set_cache_control: Literal["default_end"] | None = None
    """Set explicit cache control markers, for example for Anthropic models"""
    cost_tracking: Literal["default", "ignore_errors"] = os.getenv("MSWEA_COST_TRACKING", "default")
    """Cost tracking mode for this model. Can be "default" or "ignore_errors" (ignore errors/missing cost info)"""
    format_error_template: str = "{{ error }}"
    """Template used when the LM's output is not in the expected format."""
    observation_template: str = (
        "{% if output.exception_info %}<exception>{{output.exception_info}}</exception>\n{% endif %}"
        "<returncode>{{output.returncode}}</returncode>\n<output>\n{{output.output}}</output>"
    )
    """Template used to render the observation after executing an action."""
    multimodal_regex: str = ""
    """Regex to extract multimodal content. Empty string disables multimodal processing."""
    tools: list[str] | None = None
    """Optional list of built-in tool names to expose (defaults to bash-only when None)."""
    provider_id: str = ""
    """Optional provider ID resolved from settings.json for display purposes."""
    timeout: int = 120
    """Request timeout in seconds for completion/streaming calls."""
    context_window: int = 0
    """Optional context window override (tokens) for compaction and TUI usage display."""
    reasoning_effort: str = "high"
    """Thinking/reasoning effort level: off | low | medium | high | max (defaults to high)."""


_ANTHROPIC_THINKING_BUDGETS: dict[str, int] = {
    "low": 1024,
    "medium": 2048,
    "high": 4096,
    "max": 16384,
}


class LitellmModel:
    supports_streaming: bool = True
    abort_exceptions: list[type[Exception]] = [
        litellm.exceptions.UnsupportedParamsError,
        litellm.exceptions.NotFoundError,
        litellm.exceptions.PermissionDeniedError,
        litellm.exceptions.ContextWindowExceededError,
        litellm.exceptions.AuthenticationError,
        KeyboardInterrupt,
        UserInterruption,
    ]

    def __init__(self, *, config_class: Callable = LitellmModelConfig, **kwargs):
        self.config = config_class(**kwargs)
        if self.config.litellm_model_registry and Path(self.config.litellm_model_registry).is_file():
            litellm.utils.register_model(json.loads(Path(self.config.litellm_model_registry).read_text()))
        if self.config.tools:
            from minisweagent.tools import create_tool_registry

            registry = create_tool_registry(self.config.tools)
            self._tool_schemas = registry.schemas()
            self._allowed_tools: dict[str, dict] | None = registry.allowed_tools()
        else:
            self._tool_schemas = [BASH_TOOL]
            self._allowed_tools = None

    @staticmethod
    def _close_stream(stream: Any) -> None:
        close_fn = getattr(stream, "close", None)
        if callable(close_fn):
            try:
                close_fn()
            except Exception:
                pass

    @staticmethod
    def _raise_if_cancelled(cancel_event: threading.Event | None, msg: str) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise UserInterruption(
                {
                    "role": "user",
                    "content": msg,
                    "extra": {"interrupt_type": "UserCancel"},
                }
            )

    def _apply_reasoning_effort(self, call_kwargs: dict[str, Any]) -> None:
        effort = (self.config.reasoning_effort or "").strip().lower()
        if effort in ("none", "disabled", "false"):
            effort = "off"
        if effort in ("", "off"):
            return
        if "reasoning_effort" in call_kwargs or "thinking" in call_kwargs:
            return
        model_lower = self.config.model_name.lower()
        if model_lower.startswith("gemini/"):
            call_kwargs["reasoning_effort"] = "high" if effort == "max" else effort
        elif model_lower.startswith("anthropic/") and "claude" not in model_lower:
            extra_body = dict(call_kwargs.get("extra_body") or {})
            extra_body.setdefault(
                "thinking",
                {"type": "enabled", "budget_tokens": _ANTHROPIC_THINKING_BUDGETS.get(effort, 4096)},
            )
            call_kwargs["extra_body"] = extra_body
        else:
            call_kwargs["reasoning_effort"] = effort

    @staticmethod
    def _strip_reasoning_params(call_kwargs: dict[str, Any]) -> bool:
        removed = False
        for key in ("reasoning_effort", "thinking"):
            if key in call_kwargs:
                call_kwargs.pop(key, None)
                removed = True
        if isinstance(call_kwargs.get("extra_body"), dict) and "thinking" in call_kwargs["extra_body"]:
            extra_body = dict(call_kwargs["extra_body"])
            extra_body.pop("thinking", None)
            if extra_body:
                call_kwargs["extra_body"] = extra_body
            else:
                call_kwargs.pop("extra_body", None)
            removed = True
        return removed

    def _completion_with_fallback(self, messages: list[dict[str, str]], call_kwargs: dict[str, Any]):
        kwargs = dict(call_kwargs)
        for _ in range(3):
            try:
                return litellm.completion(
                    model=self.config.model_name,
                    messages=messages,
                    tools=self._tool_schemas,
                    **kwargs,
                )
            except (litellm.exceptions.BadRequestError, litellm.exceptions.UnsupportedParamsError) as e:
                err_lower = str(e).lower()
                if "stream_options" in err_lower and "stream_options" in kwargs:
                    kwargs.pop("stream_options", None)
                    continue
                if any(tok in err_lower for tok in ("reasoning_effort", "reasoning", "thinking")):
                    if self._strip_reasoning_params(kwargs):
                        continue
                raise
        return litellm.completion(
            model=self.config.model_name,
            messages=messages,
            tools=self._tool_schemas,
            **kwargs,
        )

    def _query(
        self,
        messages: list[dict[str, str]],
        *,
        on_stream_event: Callable[[str, str], None] | None = None,
        use_stream: bool = True,
        cancel_event: threading.Event | None = None,
        **kwargs,
    ):
        self._raise_if_cancelled(cancel_event, "[Model query interrupted by user]")
        try:
            call_kwargs = self.config.model_kwargs | kwargs
            call_kwargs.setdefault("timeout", self.config.timeout)
            self._apply_reasoning_effort(call_kwargs)
            if on_stream_event is None or not use_stream:
                call_kwargs.pop("stream", None)
                call_kwargs.pop("stream_options", None)
                if cancel_event is None:
                    return self._completion_with_fallback(messages, call_kwargs)
                result_q: queue.Queue[tuple[str, Any]] = queue.Queue(maxsize=1)

                def _nonstream_worker() -> None:
                    try:
                        resp = self._completion_with_fallback(messages, call_kwargs)
                        result_q.put(("ok", resp))
                    except BaseException as exc:
                        result_q.put(("err", exc))

                threading.Thread(target=_nonstream_worker, daemon=True).start()
                while True:
                    self._raise_if_cancelled(cancel_event, "[Model query interrupted by user]")
                    try:
                        kind, payload = result_q.get(timeout=0.05)
                    except queue.Empty:
                        continue
                    if kind == "err":
                        raise payload
                    return payload

            call_kwargs.setdefault("stream", True)
            call_kwargs.setdefault("stream_options", {"include_usage": True})
            chunks: list[Any] = []
            if cancel_event is None:
                stream = self._completion_with_fallback(messages, call_kwargs)
                for chunk in stream:
                    chunks.append(chunk)
                    self._emit_stream_chunk(chunk, on_stream_event)
            else:
                chunk_q: queue.Queue[tuple[str, Any]] = queue.Queue()
                stream_holder: list[Any] = [None]

                def _stream_worker() -> None:
                    try:
                        s = self._completion_with_fallback(messages, call_kwargs)
                        stream_holder[0] = s
                        for c in s:
                            if cancel_event.is_set():
                                break
                            chunk_q.put(("chunk", c))
                        chunk_q.put(("done", None))
                    except BaseException as exc:
                        chunk_q.put(("err", exc))

                threading.Thread(target=_stream_worker, daemon=True).start()
                try:
                    while True:
                        if cancel_event.is_set():
                            self._close_stream(stream_holder[0])
                            raise UserInterruption(
                                {
                                    "role": "user",
                                    "content": "[Model stream interrupted by user]",
                                    "extra": {"interrupt_type": "UserCancel"},
                                }
                            )
                        try:
                            kind, payload = chunk_q.get(timeout=0.05)
                        except queue.Empty:
                            continue
                        if kind == "done":
                            break
                        if kind == "err":
                            raise payload
                        chunks.append(payload)
                        self._emit_stream_chunk(payload, on_stream_event)
                except UserInterruption:
                    self._close_stream(stream_holder[0])
                    raise
            if not chunks:
                raise RuntimeError("Empty streaming response from model")
            rebuilt = litellm.stream_chunk_builder(chunks, messages=messages)
            if rebuilt is None or not getattr(rebuilt, "choices", None):
                raise RuntimeError("Incomplete streaming response from model")
            return rebuilt
        except litellm.exceptions.AuthenticationError as e:
            e.message += " You can permanently set your API key with `mini-extra config set KEY VALUE`."
            raise e

    @staticmethod
    def _emit_stream_chunk(chunk: Any, on_stream_event: Callable[[str, str], None]) -> None:
        choices = getattr(chunk, "choices", None)
        if not choices:
            return
        delta = getattr(choices[0], "delta", None)
        if delta is None:
            return
        rc = delta.get("reasoning_content") if isinstance(delta, dict) else getattr(delta, "reasoning_content", None)
        if rc:
            on_stream_event("reasoning", rc)
        txt = delta.get("content") if isinstance(delta, dict) else getattr(delta, "content", None)
        if txt:
            on_stream_event("content", txt)

    def _prepare_messages_for_api(self, messages: list[dict]) -> list[dict]:
        prepared = [{k: v for k, v in msg.items() if k != "extra"} for msg in messages]
        prepared = _reorder_anthropic_thinking_blocks(prepared)
        return set_cache_control(prepared, mode=self.config.set_cache_control)

    def query(self, messages: list[dict[str, str]], **kwargs) -> dict:
        on_stream_event = kwargs.pop("on_stream_event", None)
        cancel_event = kwargs.pop("cancel_event", None)
        for attempt_idx, attempt in enumerate(retry(logger=logger, abort_exceptions=self.abort_exceptions)):
            with attempt:
                if on_stream_event is not None and attempt_idx > 0:
                    on_stream_event("reset", "")
                use_stream = on_stream_event is not None and attempt_idx < 2
                response = self._query(
                    self._prepare_messages_for_api(messages),
                    on_stream_event=on_stream_event,
                    use_stream=use_stream,
                    cancel_event=cancel_event,
                    **kwargs,
                )
        cost_output = self._calculate_cost(response)
        GLOBAL_MODEL_STATS.add(cost_output["cost"])
        usage_obj = getattr(response, "usage", None)
        usage_dict: dict[str, int] = {}
        if usage_obj is not None:
            for key in ("prompt_tokens", "completion_tokens", "total_tokens"):
                val = usage_obj.get(key) if isinstance(usage_obj, dict) else getattr(usage_obj, key, None)
                if isinstance(val, int):
                    usage_dict[key] = val
        # Note: all model.query() implementations must persist the response and cost on FormatError.
        try:
            actions = self._parse_actions(response)
        except FormatError as e:
            e.messages[0]["extra"].update(cost_output)
            try:
                e.messages[0]["extra"]["response"] = response.model_dump(mode="json")
            except Exception:
                # model_dump failed (e.g. unserializable object); fall back to repr
                # so the spec contract ("response MUST be persisted") holds unconditionally.
                e.messages[0]["extra"]["response"] = repr(response)
            raise
        message = response.choices[0].message.model_dump()
        message["extra"] = {
            "actions": actions,
            "response": response.model_dump(),
            **cost_output,
            "timestamp": time.time(),
        }
        if usage_dict:
            message["extra"]["usage"] = usage_dict
        return message

    def _calculate_cost(self, response) -> dict[str, float]:
        try:
            cost = litellm.cost_calculator.completion_cost(response, model=self.config.model_name)
            if cost <= 0.0:
                raise ValueError(f"Cost must be > 0.0, got {cost}")
        except Exception as e:
            cost = 0.0
            if self.config.cost_tracking != "ignore_errors":
                msg = (
                    f"Error calculating cost for model {self.config.model_name}: {e}, perhaps it's not registered? "
                    "You can ignore this issue from your config file with cost_tracking: 'ignore_errors' or "
                    "globally with export MSWEA_COST_TRACKING='ignore_errors'. "
                    "Alternatively check the 'Cost tracking' section in the documentation at "
                    "https://klieret.short.gy/mini-local-models. "
                    " Still stuck? Please open a github issue at https://github.com/SWE-agent/mini-swe-agent/issues/new/choose!"
                )
                logger.critical(msg)
                raise RuntimeError(msg) from e
        return {"cost": cost}

    def _parse_actions(self, response) -> list[dict]:
        """Parse tool calls from the response. Raises FormatError if unknown tool."""
        tool_calls = response.choices[0].message.tool_calls or []
        shell_tool = "powershell" if "powershell" in (self._allowed_tools or {}) else "bash"
        return parse_toolcall_actions(
            tool_calls,
            format_error_template=self.config.format_error_template,
            template_kwargs={
                "finish_reason": response.choices[0].finish_reason,
                "shell_tool": shell_tool,
            },
            allowed_tools=self._allowed_tools,
        )

    def format_message(self, **kwargs) -> dict:
        return expand_multimodal_content(kwargs, pattern=self.config.multimodal_regex)

    def format_observation_messages(
        self, message: dict, outputs: list[dict], template_vars: dict | None = None
    ) -> list[dict]:
        """Format execution outputs into tool result messages."""
        actions = message.get("extra", {}).get("actions", [])
        return format_toolcall_observation_messages(
            actions=actions,
            outputs=outputs,
            observation_template=self.config.observation_template,
            template_vars=template_vars,
            multimodal_regex=self.config.multimodal_regex,
        )

    def get_template_vars(self, **kwargs) -> dict[str, Any]:
        return self.config.model_dump()

    def serialize(self) -> dict:
        return {
            "info": {
                "config": {
                    "model": self.config.model_dump(mode="json"),
                    "model_type": f"{self.__class__.__module__}.{self.__class__.__name__}",
                },
            }
        }

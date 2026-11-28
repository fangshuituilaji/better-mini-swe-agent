"""Parse actions & format observations with toolcalls"""

import json
import time

from jinja2 import Environment, StrictUndefined

from minisweagent.exceptions import FormatError
from minisweagent.models.utils.openai_multimodal import expand_multimodal_content

_JINJA_ENV = Environment(undefined=StrictUndefined)
_JINJA_ENV.policies["json.dumps_kwargs"] = {"ensure_ascii": False}

BASH_TOOL = {
    "type": "function",
    "function": {
        "name": "bash",
        "description": "Execute a bash command",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {
                    "type": "string",
                    "description": "The bash command to execute",
                },
                "cwd": {
                    "type": "string",
                    "description": "Optional working directory for this command (defaults to workspace root)",
                },
            },
            "required": ["command"],
        },
    },
}


def parse_toolcall_actions(
    tool_calls: list,
    *,
    format_error_template: str,
    template_kwargs: dict | None = None,
    allowed_tools: dict[str, dict] | None = None,
) -> list[dict]:
    """Parse tool calls from the response. Raises FormatError if unknown tool or invalid args.

    ``template_kwargs`` are extra variables exposed to ``format_error_template`` (e.g.
    ``{"finish_reason": ...}`` so a template can distinguish a real format mistake from a
    ``max_tokens`` truncation).
    """
    template_kwargs = template_kwargs or {}
    if not tool_calls:
        raise FormatError(
            {
                "role": "user",
                "content": _JINJA_ENV.from_string(format_error_template).render(
                    error="No tool calls found in the response. Every response MUST include at least one tool call.",
                    actions=[],
                    has_tool_calls=False,
                    **template_kwargs,
                ),
                "extra": {"interrupt_type": "FormatError"},
            }
        )
    actions = []
    for tool_call in tool_calls:
        error_msg = ""
        args = {}
        try:
            args = json.loads(tool_call.function.arguments)
        except Exception as e:
            error_msg = f"Error parsing tool call arguments: {e}."

        tool_name = tool_call.function.name
        if allowed_tools is None:
            if tool_name != "bash":
                error_msg += f"Unknown tool '{tool_name}'."
            if not isinstance(args, dict) or "command" not in args:
                error_msg += "Missing 'command' argument in bash tool call."
        else:
            schema = allowed_tools.get(tool_name)
            if schema is None:
                error_msg += f"Unknown tool '{tool_name}'."
            elif not isinstance(args, dict):
                error_msg += f"Arguments for '{tool_name}' must be a JSON object."
            else:
                required = schema.get("function", {}).get("parameters", {}).get("required", [])
                for req_key in required:
                    if req_key not in args:
                        error_msg += f"Missing '{req_key}' argument in {tool_name} tool call."

        if error_msg:
            raise FormatError(
                {
                    "role": "user",
                    "content": _JINJA_ENV.from_string(format_error_template).render(
                        actions=[], error=error_msg.strip(), has_tool_calls=True, **template_kwargs
                    ),
                    "extra": {"interrupt_type": "FormatError"},
                }
            )
        if allowed_tools is None:
            actions.append({"command": args["command"], "tool_call_id": tool_call.id})
        elif tool_name in ("bash", "powershell"):
            actions.append({"tool_name": tool_name, "command": args["command"], "args": args, "tool_call_id": tool_call.id})
        else:
            actions.append({"tool_name": tool_name, "args": args, "tool_call_id": tool_call.id})
    return actions


def format_toolcall_observation_messages(
    *,
    actions: list[dict],
    outputs: list[dict],
    observation_template: str,
    template_vars: dict | None = None,
    multimodal_regex: str = "",
) -> list[dict]:
    """Format execution outputs into tool result messages."""
    not_executed = {"output": "", "returncode": -1, "exception_info": "action was not executed"}
    padded_outputs = outputs + [not_executed] * (len(actions) - len(outputs))
    results = []
    for action, output in zip(actions, padded_outputs):
        content = _JINJA_ENV.from_string(observation_template).render(
            output=output, **(template_vars or {})
        )
        raw_extra = dict(output.get("extra") or {})
        attached_images = raw_extra.pop("attached_images", None)
        if isinstance(attached_images, list) and attached_images:
            raw_extra["images"] = [
                img
                if isinstance(img, dict)
                else {
                    "name": getattr(img, "name", ""),
                    "mime_type": getattr(img, "mime_type", ""),
                    "size_bytes": getattr(img, "size_bytes", 0),
                }
                for img in attached_images
            ]
        msg = {
            "content": content,
            "extra": {
                "raw_output": output.get("output", ""),
                "returncode": output.get("returncode"),
                "timestamp": time.time(),
                "exception_info": output.get("exception_info"),
                **raw_extra,
            },
        }
        if "tool_call_id" in action:
            msg["tool_call_id"] = action["tool_call_id"]
            msg["role"] = "tool"
        else:
            msg["role"] = "user"  # human issued commands
        if multimodal_regex:
            msg = expand_multimodal_content(msg, pattern=multimodal_regex)
        results.append(msg)
    return results

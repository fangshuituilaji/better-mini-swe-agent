"""Pi-inspired token-threshold context compaction for long-running sessions."""

from __future__ import annotations

from typing import Any

_DEFAULT_CONTEXT_WINDOW = 128_000
_COMPACTION_SYSTEM_PROMPT = (
    "You are summarizing an earlier coding-agent conversation so the agent can continue seamlessly. "
    "Output a concise structured Markdown summary with: 1) User Goal, 2) Files Read/Modified, "
    "3) Key Findings & Decisions, 4) Remaining Work. Be factual and compact."
)


def _message_text_len(msg: dict[str, Any]) -> int:
    total = 0
    content = msg.get("content")
    if isinstance(content, str):
        total += len(content)
    elif isinstance(content, list):
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "image_url":
                    total += 3000
                else:
                    total += len(str(item.get("text", "")))
    if tc := msg.get("tool_calls"):
        total += len(str(tc))
    return total


def _extract_compact_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict):
                if item.get("type") == "image_url":
                    parts.append("[Image]")
                elif txt := item.get("text"):
                    parts.append(str(txt))
        return " ".join(parts)
    return str(content)


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    """Estimate current prompt tokens using latest reported usage plus trailing message chars."""
    last_usage_idx = -1
    base_tokens = 0
    for idx, msg in enumerate(messages):
        usage = msg.get("extra", {}).get("usage") if isinstance(msg.get("extra"), dict) else None
        if isinstance(usage, dict) and isinstance(usage.get("total_tokens"), int):
            last_usage_idx = idx
            base_tokens = usage["total_tokens"]
    tail_chars = sum(_message_text_len(m) for m in messages[last_usage_idx + 1 :])
    return base_tokens + max(0, tail_chars // 3)


def get_context_window(model_name: str, override: int = 0) -> int:
    """Resolve model context window (max input tokens), aligning DeepSeek official 1M."""
    if override > 0:
        return override
    lower = (model_name or "").lower()
    if "deepseek-chat" in lower or "deepseek-reasoner" in lower:
        return 1_000_000
    if model_name:
        try:
            import litellm

            candidates = [model_name]
            if model_name.startswith("openai/"):
                candidates.append(model_name[len("openai/") :])
            for cand in candidates:
                try:
                    info = litellm.get_model_info(cand)
                    max_in = info.get("max_input_tokens")
                    if isinstance(max_in, int) and max_in > 0:
                        return max_in
                except Exception:
                    continue
        except Exception:
            pass
    return _DEFAULT_CONTEXT_WINDOW


def format_token_count(tokens: int) -> str:
    """Format token counts cleanly (e.g. 1.0M, 128k, 12.4k, 850)."""
    if tokens >= 1_000_000:
        return f"{tokens / 1_000_000:.1f}M"
    if tokens >= 100_000:
        return f"{round(tokens / 1024)}k"
    if tokens >= 1_000:
        return f"{tokens / 1_000:.1f}k"
    return str(tokens)


def format_context_usage(
    messages: list[dict[str, Any]],
    *,
    model_name: str,
    context_window: int = 0,
) -> tuple[str, float]:
    """Return (display_label, usage_ratio) for the TUI bottom bar."""
    used = estimate_messages_tokens(messages) if messages else 0
    window = get_context_window(model_name, override=context_window)
    ratio = min(1.0, used / window) if window > 0 else 0.0
    label = f"上下文 {format_token_count(used)} / {format_token_count(window)} ({ratio * 100:.1f}%)"
    return label, ratio


def should_compact(
    messages: list[dict[str, Any]],
    *,
    model_name: str,
    reserve_tokens: int = 16_384,
    context_window: int = 0,
) -> bool:
    """Return True when estimated tokens exceed context_window - reserve_tokens."""
    if len(messages) <= 6:
        return False
    window = get_context_window(model_name, override=context_window)
    threshold = max(4_096, window - reserve_tokens)
    return estimate_messages_tokens(messages) > threshold


def _find_safe_split_index(messages: list[dict[str, Any]], keep_recent: int) -> int:
    """Keep system message (0) and >= keep_recent tail messages without splitting tool_calls/tool pairs."""
    if len(messages) <= keep_recent + 2:
        return 1
    split = max(1, len(messages) - keep_recent)
    while split > 1 and messages[split].get("role") == "tool":
        split -= 1
    if split > 1 and messages[split - 1].get("tool_calls"):
        split -= 1
    return max(1, split)


def _deterministic_digest(middle: list[dict[str, Any]]) -> str:
    lines: list[str] = ["### 上下文压缩摘要（自动归档）"]
    for msg in middle:
        role = msg.get("role", "unknown")
        snippet = " ".join(_extract_compact_text(msg.get("content", "")).split())
        if snippet:
            lines.append(f"- [{role}] {snippet[:180]}{'...' if len(snippet) > 180 else ''}")
    return "\n".join(lines[:24])


def compact_messages(
    messages: list[dict[str, Any]],
    *,
    model: Any = None,
    keep_recent: int = 4,
) -> tuple[list[dict[str, Any]], str]:
    """Compress middle history into a structured handoff summary, preserving system & recent tail."""
    if len(messages) <= keep_recent + 2:
        return list(messages), ""

    split = _find_safe_split_index(messages, keep_recent)
    if split <= 1:
        return list(messages), ""

    head = messages[0]
    middle = messages[1:split]
    tail = messages[split:]

    summary = ""
    if model is not None and hasattr(model, "_query"):
        try:
            transcript_parts = []
            for m in middle:
                txt = _extract_compact_text(m.get("content", ""))
                transcript_parts.append(f"[{m.get('role', 'msg')}]: {txt[:1200]}")
            prompt_msgs = [
                {"role": "system", "content": _COMPACTION_SYSTEM_PROMPT},
                {"role": "user", "content": "\n\n".join(transcript_parts)},
            ]
            resp = model._query(prompt_msgs, on_stream_event=None, use_stream=False)
            summary = (getattr(resp.choices[0].message, "content", "") or "").strip()
        except Exception:
            summary = ""

    if not summary:
        summary = _deterministic_digest(middle)

    summary_msg = {
        "role": "user",
        "content": f"[Earlier conversation compacted]\n\n{summary}",
        "extra": {"compaction": True, "compacted_count": len(middle)},
    }
    return [head, summary_msg, *tail], summary

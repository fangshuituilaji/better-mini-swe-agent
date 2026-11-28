"""Tests for token-threshold context compaction."""

from minisweagent.agents.compaction import (
    compact_messages,
    estimate_messages_tokens,
    format_context_usage,
    get_context_window,
    should_compact,
)


def test_get_context_window_and_format_usage():
    assert get_context_window("openai/deepseek-chat") == 1_000_000
    assert get_context_window("deepseek/deepseek-reasoner") == 1_000_000
    assert get_context_window("openai/gpt-4o") >= 128_000
    assert get_context_window("custom/model", override=256_000) == 256_000

    label, ratio = format_context_usage(
        [{"role": "user", "content": "hi", "extra": {"usage": {"total_tokens": 12_400}}}],
        model_name="openai/deepseek-chat",
    )
    assert "上下文" in label
    assert "/ 1.0M" in label
    assert 0.01 < ratio < 0.02


def test_estimate_and_should_compact():
    msgs = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "u1"},
        {"role": "assistant", "content": "a1", "extra": {"usage": {"total_tokens": 1000}}},
        {"role": "user", "content": "x" * 300},
    ]
    est = estimate_messages_tokens(msgs)
    assert est >= 1100
    assert not should_compact(msgs, model_name="gpt-4o", context_window=128_000)

    long_msgs = [{"role": "system", "content": "sys"}] + [
        {"role": "user" if i % 2 == 0 else "assistant", "content": "y" * 2000} for i in range(10)
    ]
    assert should_compact(long_msgs, model_name="gpt-4o", reserve_tokens=2000, context_window=6000)


def test_compact_preserves_system_and_tool_call_pairs():
    msgs = [
        {"role": "system", "content": "system prompt"},
        {"role": "user", "content": "step 1"},
        {"role": "assistant", "content": "ans 1"},
        {"role": "user", "content": "step 2"},
        {"role": "assistant", "content": "ans 2"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "tool out"},
        {"role": "user", "content": "latest"},
    ]
    compacted, summary = compact_messages(msgs, model=None, keep_recent=2)
    assert summary
    assert compacted[0]["role"] == "system"
    assert compacted[1]["extra"]["compaction"] is True
    # Ensure tool_calls assistant message and its tool response are kept together
    roles = [m["role"] for m in compacted]
    assert "tool" in roles
    tool_idx = roles.index("tool")
    assert compacted[tool_idx - 1].get("tool_calls")


def test_compaction_preserves_multimodal_safety():
    from minisweagent.agents.compaction import compact_messages, estimate_messages_tokens

    msgs = [
        {"role": "system", "content": "sys"},
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "看图"},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA" * 100}},
            ],
        },
        {"role": "assistant", "content": "收到"},
        {"role": "user", "content": "下一步"},
        {"role": "assistant", "content": "好的"},
        {"role": "user", "content": "继续"},
        {"role": "assistant", "content": "完成"},
    ]
    assert estimate_messages_tokens(msgs) >= 1000
    compacted, summary = compact_messages(msgs, model=None, keep_recent=2)
    assert "[Image]" in summary
    assert "base64,AAAA" not in summary
    assert len(compacted) < len(msgs)

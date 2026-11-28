"""Core tool specification dataclass for mini-swe-agent."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    """Declarative specification for a single agent tool."""

    name: str
    schema: dict[str, Any]
    handler: Callable[[dict[str, Any], str], dict[str, Any]]
    read_only: bool = False
    label: str = ""
    icon: str = "⚙"
    summarize: Callable[[dict[str, Any]], str] | None = None
    format_input: Callable[[dict[str, Any]], str] | None = None

    def display_label(self) -> str:
        return self.label or self.name

    def summary_text(self, args: dict[str, Any]) -> str:
        if self.summarize is None:
            return ""
        return self.summarize(args)

    def input_text(self, args: dict[str, Any]) -> str:
        if self.format_input is None:
            return f"{self.name}({args})"
        return self.format_input(args)

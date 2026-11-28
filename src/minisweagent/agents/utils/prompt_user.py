from typing import Any

from prompt_toolkit.formatted_text.html import HTML
from prompt_toolkit.history import FileHistory
from prompt_toolkit.shortcuts import PromptSession

from minisweagent import global_config_dir

_history = FileHistory(global_config_dir / "interactive_history.txt")


class _LazyPromptSession:
    """Defer PromptSession creation until .prompt() is called so non-console runs never crash on import."""

    def __init__(self, **kwargs: Any) -> None:
        self._kwargs = kwargs
        self._session: PromptSession | None = None

    def _get(self) -> PromptSession:
        if self._session is None:
            self._session = PromptSession(history=_history, **self._kwargs)
        return self._session

    def prompt(self, *args: Any, **kwargs: Any) -> str:
        return self._get().prompt(*args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._get(), name)


prompt_session = _LazyPromptSession()
_multiline_prompt_session = _LazyPromptSession(multiline=True)


def _multiline_prompt() -> str:
    return _multiline_prompt_session.prompt(
        "",
        bottom_toolbar=HTML(
            "Submit message: <b fg='yellow' bg='black'>Esc, then Enter</b> | "
            "Navigate history: <b fg='yellow' bg='black'>Arrow Up/Down</b> | "
            "Search history: <b fg='yellow' bg='black'>Ctrl+R</b>"
        ),
    )

# ❤️ Contributing to Better Mini SWE Agent

We welcome issues, bug reports, and pull requests for **Better Mini SWE Agent** (`better-mini-swe-agent`)!

## Areas of Help

- **TUI & UX**: Textual TUI refinements, keyboard navigation, and Windows terminal compatibility.
- **Model Providers & Integrations**: New provider presets in `src/minisweagent/config/providers.py` and external manager adapters in `integrations/` (Magpie, CC Switch, etc.).
- **Tools**: Clean, well-tested built-in tools under `src/minisweagent/tools/`.
- **Bug Reports & Docs**: Open an issue at [fangshuituilaji/better-mini-swe-agent/issues](https://github.com/fangshuituilaji/better-mini-swe-agent/issues).

## Design & Coding Guidelines

- Follow the repository conventions in [`AGENTS.md`](https://github.com/fangshuituilaji/better-mini-swe-agent/blob/main/AGENTS.md): keep functions concise, typed (`list` over `List`), use `pathlib.Path` with explicit `encoding="utf-8"`, and avoid unnecessary dependencies.
- Write tests with `pytest` (avoid mocking unless strictly necessary).

## Development Setup

```bash
git clone https://github.com/fangshuituilaji/better-mini-swe-agent.git
cd better-mini-swe-agent
uv sync --extra dev
uv run pytest -q
```

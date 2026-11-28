#!/usr/bin/env python3

"""Run mini-SWE-agent in your local environment. This is the default executable `mini`."""
# Read this first: https://mini-swe-agent.com/latest/usage/mini/  (usage)

import os
from pathlib import Path
from typing import Any

import typer
from rich.console import Console

from minisweagent import __version__, global_config_dir
from minisweagent.agents import get_agent
from minisweagent.agents.utils.prompt_user import _multiline_prompt, prompt_session
from minisweagent.config import builtin_config_dir, get_config_from_spec
from minisweagent.environments import get_environment
from minisweagent.models import get_model
from minisweagent.run.utilities.config import configure_if_first_time
from minisweagent.utils.serialize import UNSET, recursive_merge

DEFAULT_CONFIG_FILE = Path(os.getenv("MSWEA_MINI_CONFIG_PATH", builtin_config_dir / "chat.yaml"))
DEFAULT_OUTPUT_FILE = global_config_dir / "last_mini_run.traj.json"


_HELP_TEXT = """Run mini-SWE-agent in your local environment.

[not dim]
More information about the usage: [bold green]https://mini-swe-agent.com/latest/usage/mini/[/bold green]
[/not dim]
"""

_CONFIG_SPEC_HELP_TEXT = """Path to config files, filenames, or key-value pairs.

[bold red]IMPORTANT:[/bold red] [red]If you set this option, the default config file will not be used.[/red]
So you need to explicitly set it e.g., with [bold green]-c mini.yaml <other options>[/bold green]

Multiple configs will be recursively merged.

Examples:

[bold red]-c model.model_kwargs.temperature=0[/bold red] [red]You forgot to add the default config file! See above.[/red]

[bold green]-c mini.yaml -c model.model_kwargs.temperature=0.5[/bold green]

[bold green]-c swebench.yaml agent.mode=yolo[/bold green]
"""

console = Console(highlight=False)
app = typer.Typer(rich_markup_mode="rich")


def _version_callback(value: bool) -> None:
    if value:
        typer.echo(f"better-mini-swe-agent {__version__}")
        raise typer.Exit()


# fmt: off
@app.command(help=_HELP_TEXT)
def main(
    model_name: str | None = typer.Option(None, "-m", "--model", help="Model to use",),
    provider: str | None = typer.Option(None, "-p", "--provider", help="Model provider ID from ~/.better-mini-swe-agent/settings.json"),
    effort: str | None = typer.Option(None, "--effort", help="Thinking effort level: off | low | medium | high | max"),
    model_class: str | None = typer.Option(None, "--model-class", help="Model class to use (e.g., 'litellm' or 'minisweagent.models.litellm_model.LitellmModel')", rich_help_panel="Advanced"),
    agent_class: str | None = typer.Option(None, "--agent-class", help="Agent class to use (e.g., 'interactive' or 'minisweagent.agents.interactive.InteractiveAgent')", rich_help_panel="Advanced"),
    environment_class: str | None = typer.Option(None, "--environment-class", help="Environment class to use (e.g., 'local' or 'minisweagent.environments.local.LocalEnvironment')", rich_help_panel="Advanced"),
    task: str | None = typer.Option(None, "-t", "--task", help="Task/problem statement", show_default=False),
    yolo: bool = typer.Option(False, "-y", "--yolo", help="Run without confirmation"),
    cost_limit: float | None = typer.Option(None, "-l", "--cost-limit", help="Cost limit. Set to 0 to disable."),
    config_spec: list[str] = typer.Option([str(DEFAULT_CONFIG_FILE)], "-c", "--config", help=_CONFIG_SPEC_HELP_TEXT),
    output: Path | None = typer.Option(DEFAULT_OUTPUT_FILE, "-o", "--output", help="Output trajectory file"),
    exit_immediately: bool = typer.Option(False, "--exit-immediately", help="Exit immediately when the agent wants to finish instead of prompting.", rich_help_panel="Advanced"),
    version: bool = typer.Option(False, "-v", "--version", callback=_version_callback, is_eager=True, help="Show version and exit."),
) -> Any:
    # fmt: on
    # Build the config from the command line arguments
    provider_val = provider if isinstance(provider, str) and provider else UNSET
    effort_val: Any = UNSET
    if isinstance(effort, str) and effort.strip():
        from minisweagent.config.providers import normalize_effort

        try:
            effort_val = normalize_effort(effort)
        except ValueError as e:
            console.print(f"[bold red]{e}[/bold red]")
            raise typer.Exit(code=1) from e
    configs = [get_config_from_spec(spec) for spec in config_spec]
    configs.append({
        "run": {
            "task": task or UNSET,
        },
        "agent": {
            "agent_class": agent_class or UNSET,
            "mode": "yolo" if yolo else UNSET,
            "cost_limit": cost_limit if cost_limit is not None else UNSET,
            "confirm_exit": False if exit_immediately else UNSET,
            "output_path": output or UNSET,
        },
        "model": {
            "model_class": model_class or UNSET,
            "model_name": model_name or UNSET,
            "provider": provider_val,
            "reasoning_effort": effort_val,
        },
        "environment": {
            "environment_class": environment_class or UNSET,
        },
    })
    config = recursive_merge(*configs)
    agent_cfg = config.get("agent", {})
    is_tui = agent_cfg.get("agent_class") in ("tui", "minisweagent.agents.tui.TuiAgent")
    if is_tui:
        pass
    else:
        configure_if_first_time()
        if agent_cfg.get("chat_mode"):
            import litellm

            litellm.suppress_debug_info = True
        else:
            console.print(f"Building agent config from specs: [bold green]{config_spec}[/bold green]")

    if (run_task := config.get("run", {}).get("task", UNSET)) is UNSET:
        if is_tui:
            run_task = ""
        elif agent_cfg.get("chat_mode"):
            console.print(
                f"[dim]mini chat ({config.get('agent', {}).get('mode', 'yolo')}) · /h help · /m multiline · /exit quit[/dim]"
            )
            while True:
                try:
                    raw = prompt_session.prompt("> ").strip()
                except (EOFError, KeyboardInterrupt):
                    return None
                if not raw:
                    continue
                if raw in {"/exit", "/quit"}:
                    return None
                if raw == "/m":
                    raw = _multiline_prompt().strip()
                    if not raw:
                        continue
                run_task = raw
                break
        else:
            console.print("[bold yellow]What do you want to do?")
            run_task = _multiline_prompt()
            console.print("[bold green]Got that, thanks![/bold green]")

    if is_tui:
        from minisweagent.agents.tui import LazyModel

        model = LazyModel(config.get("model", {}))
    else:
        model = get_model(config=config.get("model", {}))
    env = get_environment(config.get("environment", {}), default_type="local")
    agent = get_agent(model, env, config.get("agent", {}), default_type="interactive")
    agent.run(run_task)
    if (output_path := config.get("agent", {}).get("output_path")):
        console.print(f"Saved trajectory to [bold green]'{output_path}'[/bold green]")
    return agent


if __name__ == "__main__":
    app()

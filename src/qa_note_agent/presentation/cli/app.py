from typing import Literal

import typer

from qa_note_agent.presentation.cli.commands.register import register_commands
from qa_note_agent.presentation.cli.dependencies import CliContext


def create_app(*, name: str, version: str, context: CliContext) -> typer.Typer:
    """Create CLI application."""
    app = _create_typer_app(name=name, version=version)
    _setup_app(app=app, context=context)

    return app


def _create_typer_app(*, name: str, version: str) -> typer.Typer:
    """Create base Typer application."""
    rich_markup_mode: Literal["markdown", "rich"] = "rich"

    return typer.Typer(
        name=name,
        help=f"{name} {version}",
        rich_markup_mode=rich_markup_mode,
        add_completion=True,
        no_args_is_help=True,
        pretty_exceptions_enable=False,
        pretty_exceptions_show_locals=False,
    )


def _setup_app(
    *,
    app: typer.Typer,
    context: CliContext,
) -> None:
    """Setup CLI application."""
    register_commands(app=app, context=context)

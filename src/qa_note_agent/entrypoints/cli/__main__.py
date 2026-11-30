from pathlib import Path

import typer
from pydantic import ValidationError

from qa_note_agent.entrypoints.cli.bootstrap import create_application
from qa_note_agent.infrastructure.config import load_settings
from qa_note_agent.presentation.cli.error_handling import handle_errors


def main() -> None:
    """Run CLI application."""
    try:
        settings = load_settings(env_file=Path("env/.env"))
    except ValidationError as error:
        fields = sorted(
            {
                "QA_NOTE_AGENT_"
                + "__".join(str(part).upper() for part in issue["loc"])
                for issue in error.errors(
                    include_input=False,
                    include_context=False,
                )
                if issue["loc"]
            },
        )
        typer.secho(
            "Invalid configuration.",
            err=True,
            fg=typer.colors.RED,
            bold=True,
        )
        if fields:
            typer.echo("  Check: " + ", ".join(fields), err=True)
        raise SystemExit(2) from None
    except Exception:
        typer.secho(
            "Could not load configuration.",
            err=True,
            fg=typer.colors.RED,
            bold=True,
        )
        raise SystemExit(2) from None

    app = create_application(settings=settings)

    with handle_errors(debug=settings.debug):
        app(standalone_mode=False)


if __name__ == "__main__":
    main()

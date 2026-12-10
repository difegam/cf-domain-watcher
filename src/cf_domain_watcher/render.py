"""Render CLI output with rich: coloured errors and warnings on stderr.

Exports ``error`` and ``warning``. Markup and highlighting are off, so text such as ``[error]``
from a provider prints literally, and rich handles TTY and ``NO_COLOR`` detection itself.
"""

from rich.console import Console
from rich.text import Text

__all__: list[str] = ["error", "warning"]

_stdout_console = Console(highlight=False, markup=False)
_stderr_console = Console(stderr=True, highlight=False, markup=False)


def error(message: str) -> None:
    """Print ``Error: <message>`` in red on stderr."""
    _stderr_console.print(Text.assemble(("Error: ", "bold red"), (message, "red")), soft_wrap=True)


def warning(message: str) -> None:
    """Print ``Warning: <message>`` in yellow on stderr."""
    _stderr_console.print(
        Text.assemble(("Warning: ", "bold yellow"), (message, "yellow")), soft_wrap=True
    )

from io import StringIO

import pytest
from rich.console import Console

from cf_domain_watcher import render


@pytest.fixture
def stderr(monkeypatch):
    console = Console(
        file=StringIO(), force_terminal=True, highlight=False, markup=False, record=True, width=40
    )
    monkeypatch.setattr(render, "_stderr_console", console)
    return console


class TestMessages:
    def test_error_has_prefix_and_red_colour(self, stderr):
        render.error("bad token")
        assert stderr.export_text().strip() == "Error: bad token"
        assert "\x1b[" in stderr.file.getvalue()

    def test_warning_has_prefix(self, stderr):
        render.warning("careful")
        assert stderr.export_text().strip() == "Warning: careful"

    def test_markup_stays_literal(self, stderr):
        render.error("literal [bold]text[/bold]")
        assert "literal [bold]text[/bold]" in stderr.export_text()

    def test_long_messages_are_not_wrapped(self, stderr):
        message = "word " * 30
        render.error(message)
        assert message.strip() in stderr.export_text().replace("\n", "")
        assert stderr.export_text().strip().count("\n") == 0

    def test_plain_when_not_a_terminal(self, monkeypatch):
        console = Console(file=StringIO(), force_terminal=False, markup=False, record=True)
        monkeypatch.setattr(render, "_stderr_console", console)
        render.error("x")
        assert console.export_text() == "Error: x\n"

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from io import StringIO

import pytest
from rich.console import Console

from cf_domain_watcher import render
from cf_domain_watcher.registrar import Availability, Decision
from cf_domain_watcher.registry import RegistrantContact, RegistryInfo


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


@pytest.fixture
def stdout(monkeypatch):
    console = Console(
        file=StringIO(),
        force_terminal=True,
        color_system="standard",
        highlight=False,
        markup=False,
        record=True,
        width=30,
    )
    monkeypatch.setattr(render, "_stdout_console", console)
    return console


class TestInfo:
    @pytest.mark.parametrize(
        ("offset", "expected"),
        [
            (None, None),
            (timedelta(microseconds=-1), "red"),
            (timedelta(0), "red"),
            (timedelta(microseconds=1), "yellow"),
            (timedelta(days=30), "yellow"),
            (timedelta(days=30, microseconds=1), None),
        ],
        ids=["missing", "expired", "now", "future", "30-days", "after-30-days"],
    )
    def test_expiry_boundaries(self, offset, expected):
        now = datetime(2026, 12, 11, tzinfo=UTC)
        expires = now + offset if offset is not None else None
        assert render._expiry_style(expires, now) == expected

    @pytest.mark.parametrize(("days", "colour"), [(-1, "31"), (1, "33")], ids=["expired", "soon"])
    def test_expiry_colour_is_rendered(self, stdout, days, colour):
        expires = datetime.now(UTC) + timedelta(days=days)
        record = RegistryInfo(
            domain="example.com", registered=True, expires_at=expires, source="rdap"
        )
        render.info_registry(record)
        assert f"\x1b[{colour}m{expires}\x1b[0m" in stdout.file.getvalue()

    @pytest.mark.parametrize(
        ("decision", "colour"),
        [
            (Decision.BUY, "32"),
            (Decision.PREMIUM, "33"),
            (Decision.CURRENCY_MISMATCH, "33"),
            (Decision.OVER_LIMIT, "33"),
            (Decision.UNKNOWN_TIER, "33"),
            (Decision.UNAVAILABLE, None),
        ],
    )
    def test_decision_colour(self, stdout, decision, colour):
        availability = Availability(domain="example.com", registrable=False)
        render.info_cloudflare(availability, decision, max_price=Decimal(15), currency="USD")
        output = stdout.file.getvalue()
        if colour is None:
            assert f"\x1b[32m{decision}" not in output
            assert f"\x1b[33m{decision}" not in output
        else:
            assert f"\x1b[{colour}m{decision}\x1b[0m" in output

    def test_status_errors_and_untrusted_text(self, stdout):
        record = RegistryInfo(
            domain="example.com",
            registered=True,
            status=["pending delete", "active"],
            registrar="[bold]literal[/bold]\x1b[31m",
            registrant=RegistrantContact(name="A\nB"),
            source="rdap",
        )
        render.info_registry(record)
        render.info_registry_error("bad\nresponse")
        output = stdout.file.getvalue()
        text = stdout.export_text()
        assert "\x1b[33mpending delete\x1b[0m" in output
        assert "\x1b[31mlookup failed (bad\\nresponse)\x1b[0m" in output
        assert r"[bold]literal[/bold]\x1b[31m" in text
        assert r"A\nB" in text

    def test_long_values_are_not_truncated_at_narrow_width(self, stdout):
        address = "long-" * 30 + "@example.com"
        record = RegistryInfo(
            domain="example.com",
            registered=True,
            registrant=RegistrantContact(email=address),
            source="rdap",
        )
        render.info_registry(record)
        assert address in stdout.file.getvalue()
        assert "…" not in stdout.file.getvalue()

    def test_no_color_removes_colours(self, monkeypatch):
        monkeypatch.setenv("NO_COLOR", "1")
        output = StringIO()
        console = Console(file=output, force_terminal=True, color_system="standard", record=True)
        monkeypatch.setattr(render, "_stdout_console", console)
        render.info_registry_error("failed")
        assert "lookup failed (failed)" in console.export_text()
        assert "\x1b[31m" not in output.getvalue()

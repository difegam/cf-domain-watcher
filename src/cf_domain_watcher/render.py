"""Render CLI output with Rich.

Markup and highlighting are off, so provider text prints literally, and Rich handles colour
detection.
"""

from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from rich.console import Console
from rich.text import Text

from cf_domain_watcher.registrar import Decision

if TYPE_CHECKING:
    from decimal import Decimal

    from cf_domain_watcher.registrar import Availability
    from cf_domain_watcher.registry import RegistryInfo

__all__: list[str] = [
    "error",
    "info_cloudflare",
    "info_cloudflare_unconfigured",
    "info_domain",
    "info_registry",
    "info_registry_error",
    "info_terminal",
    "terminal_text",
    "warning",
]

_stdout_console = Console(highlight=False, markup=False)
_stderr_console = Console(stderr=True, highlight=False, markup=False)
_EXPIRY_WARNING = timedelta(days=30)
_RESTRICTED_DECISIONS = frozenset(
    {Decision.PREMIUM, Decision.CURRENCY_MISMATCH, Decision.OVER_LIMIT, Decision.UNKNOWN_TIER}
)


def info_terminal() -> bool:
    """Return whether info output is going directly to a terminal."""
    return _stdout_console.file.isatty()


def terminal_text(value: str) -> str:
    """Escape control characters in untrusted terminal text."""
    return "".join(
        char if char.isprintable() else char.encode("unicode_escape").decode("ascii")
        for char in value
    )


def info_domain(domain: str, *, separate: bool) -> None:
    """Print a domain heading."""
    if separate:
        _stdout_console.print()
    _stdout_console.print(Text(terminal_text(domain), style="bold"), soft_wrap=True)


def info_registry(record: RegistryInfo) -> None:
    """Print registry and registrant details."""
    _section("Registry")
    if not record.registered:
        _field("Status", f"not registered ({record.source})")
        return
    status = Text()
    for index, item in enumerate(record.status):
        if index:
            status.append(", ")
        status.append(
            terminal_text(item), style="yellow" if item.lower() == "pending delete" else ""
        )
    if not record.status:
        status.append("no status")
    status.append(f" ({record.source})")
    _field("Status", status)
    expires = record.expires_at
    _field(
        "Expires",
        str(expires) if expires is not None else "unavailable",
        style=_expiry_style(expires, datetime.now(UTC)),
    )
    _field("Changed", str(record.last_changed) if record.last_changed else "unavailable")
    _field("Registrar", record.registrar or "unavailable")
    _field("Registered", str(record.registered_at) if record.registered_at else "unavailable")
    _field("Nameservers", ", ".join(record.nameservers) or "unavailable")
    _section("Registrant")
    contact = record.registrant
    for label, value in (
        ("Name", contact.name if contact else None),
        ("Organization", contact.organization if contact else None),
        ("Email", contact.email if contact else None),
        ("Phone", contact.phone if contact else None),
        ("City", contact.city if contact else None),
        ("Region", contact.region if contact else None),
        ("Postal code", contact.postal_code if contact else None),
        ("Country", contact.country if contact else None),
    ):
        _field(label, value or "unavailable")


def info_registry_error(reason: str) -> None:
    """Print an unsuccessful registry lookup."""
    _section("Registry")
    _field("Status", f"lookup failed ({reason})", style="red")


def info_cloudflare(
    availability: Availability,
    decision: Decision,
    *,
    max_price: Decimal,
    currency: str,
) -> None:
    """Print Cloudflare availability and the purchase decision."""
    _section("Cloudflare")
    _field("Registrable", str(availability.registrable))
    _field("Tier", str(availability.tier))
    _field("Reason", str(availability.reason))
    price = (
        f"{availability.price} {availability.currency}" if availability.price is not None else "-"
    )
    _field("Price", f"{price} (limit {max_price} {currency})")
    style = (
        "green"
        if decision == Decision.BUY
        else "yellow"
        if decision in _RESTRICTED_DECISIONS
        else None
    )
    _field("Decision", str(decision), style=style)


def info_cloudflare_unconfigured() -> None:
    """Print the missing Cloudflare configuration notice."""
    _section("Cloudflare")
    _field("Status", "not configured (set CFDW_CF_* and CFDW_MAX_PRICE)")


def _section(name: str) -> None:
    _stdout_console.print()
    _stdout_console.print(Text(f"  {name}", style="bold"), soft_wrap=True)


def _field(label: str, value: str | Text, *, style: str | None = None) -> None:
    line = Text(f"    {label:<12} ")
    line.append(value if isinstance(value, Text) else Text(terminal_text(value), style=style or ""))
    _stdout_console.print(line, soft_wrap=True)


def _expiry_style(expires: datetime | None, now: datetime) -> str | None:
    if expires is None:
        return None
    if expires <= now:
        return "red"
    if expires <= now + _EXPIRY_WARNING:
        return "yellow"
    return None


def error(message: str) -> None:
    """Print ``Error: <message>`` in red on stderr."""
    _stderr_console.print(Text.assemble(("Error: ", "bold red"), (message, "red")), soft_wrap=True)


def warning(message: str) -> None:
    """Print ``Warning: <message>`` in yellow on stderr."""
    _stderr_console.print(
        Text.assemble(("Warning: ", "bold yellow"), (message, "yellow")), soft_wrap=True
    )

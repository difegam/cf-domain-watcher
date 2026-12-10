"""Command-line interface: ``info`` reports, ``monitor`` alerts, ``watch`` alerts and buys.

Exports ``app`` and ``main``.
"""

import logging
import signal
import sys
import time
from decimal import Decimal  # noqa: TC003 (cyclopts reads the annotation at runtime)
from typing import TYPE_CHECKING, Any, Final

import cloudflare
import httpx
from cyclopts import App
from pydantic import ValidationError

from cf_domain_watcher import render
from cf_domain_watcher.config import Settings, normalize_domain
from cf_domain_watcher.monitor import HealthMonitor
from cf_domain_watcher.notify import Notifier
from cf_domain_watcher.registrar import decide, make_registrar
from cf_domain_watcher.registry import Registry, RegistryError
from cf_domain_watcher.watcher import Watcher

if TYPE_CHECKING:
    from types import FrameType

    from cf_domain_watcher.registrar import Registrar

__all__: list[str] = ["app", "main"]

_HTTP_TIMEOUT_SECONDS: Final = 20.0
_USER_AGENT: Final = "cf-domain-watcher"
_EXIT_CONFIG: Final = 2
_EXIT_INTERRUPTED: Final = 130
_EXIT_TERMINATED: Final = 143
_IDLE_SECONDS: Final = 86400

logger = logging.getLogger(__name__)


class _Terminated(BaseException):
    """Raised by the SIGTERM handler so ``docker stop`` unwinds the watcher cleanly."""


def _raise_terminated(_signum: int, _frame: FrameType | None) -> None:
    raise _Terminated


app = App(
    name="cf-domain-watcher",
    help="Monitor domains in the registry and register them through Cloudflare when they drop.",
    result_action="return_value",
)


@app.command
def info(*domains: str) -> int:
    """Show registry status (RDAP/WHOIS) and, if configured, Cloudflare availability and price.

    Parameters
    ----------
    domains
        Domains to look up, e.g. example.com.
    """
    settings = _load_settings()
    if settings is None:
        return _EXIT_CONFIG
    names = _domain_names(domains or tuple(settings.domains))
    if not names:
        return _EXIT_CONFIG
    max_price = settings.max_price
    cloudflare_ready = not settings.missing_for_purchase() and max_price is not None
    terminal = render.info_terminal()
    with _http_client() as http:
        registry = Registry(http)
        availability = make_registrar(settings).check(names) if cloudflare_ready else {}
        for index, name in enumerate(names):
            if terminal:
                render.info_domain(name, separate=index > 0)
            else:
                print(name)
            _print_registry(registry, name, terminal=terminal)
            if max_price is None or not cloudflare_ready:
                if terminal:
                    render.info_cloudflare_unconfigured()
                else:
                    print("  cloudflare: not configured (set CFDW_CF_* and CFDW_MAX_PRICE)")
                continue
            a = availability[name]
            price = f"{a.price} {a.currency}" if a.price is not None else "-"
            decision = decide(a, max_price=max_price, currency=settings.currency)
            if terminal:
                render.info_cloudflare(a, decision, max_price=max_price, currency=settings.currency)
            else:
                print(f"  cloudflare: registrable={a.registrable} tier={a.tier} reason={a.reason}")
                print(f"  price:      {price} (limit {settings.max_price} {settings.currency})")
                print(f"  decision:   {decision}")
    return 0


@app.command
def monitor(*domains: str) -> int:
    """Watch the registry and alert when a domain changes state or drops. Never buys.

    Needs no Cloudflare credentials. Configure CFDW_NOTIFY_URL, Resend or SMTP for alerts.

    Parameters
    ----------
    domains
        Domains to monitor, e.g. example.com.
    """
    settings = _load_settings()
    if settings is None:
        return _EXIT_CONFIG
    names = _domain_names(domains or tuple(settings.domains))
    if not names:
        return _EXIT_CONFIG
    logger.warning("monitoring %s (alerts only)", ", ".join(names))
    return _run(settings, names, buy=False)


@app.command
def watch(
    *domains: str,
    max_price: Decimal | None = None,
    dry_run: bool | None = None,
    sandbox: bool | None = None,
) -> int:
    """Monitor domains and register each one as soon as it is available within budget.

    Parameters
    ----------
    domains
        Domains to watch, e.g. example.com.
    max_price
        Override CFDW_MAX_PRICE.
    dry_run
        Override CFDW_DRY_RUN. Use --no-dry-run to arm real purchases.
    sandbox
        Override CFDW_CF_SANDBOX (Cloudflare Registrar sandbox).
    """
    overrides = {"max_price": max_price, "dry_run": dry_run, "cf_sandbox": sandbox}
    settings = _load_settings(**{k: v for k, v in overrides.items() if v is not None})
    if settings is None:
        return _EXIT_CONFIG
    names = _domain_names(domains or tuple(settings.domains))
    if not names:
        return _EXIT_CONFIG
    missing = settings.missing_for_purchase()
    if missing:
        render.error(f"watch needs: {', '.join(missing)} (or use 'monitor')")
        return _EXIT_CONFIG
    mode = "DRY RUN (nothing will be bought)" if settings.dry_run else "ARMED (will buy)"
    logger.warning(
        "watching %s | %s | max %s %s | sandbox=%s",
        ", ".join(names),
        mode,
        settings.max_price,
        settings.currency,
        settings.cf_sandbox,
    )
    return _run(settings, names, buy=True)


def _run(settings: Settings, names: list[str], *, buy: bool) -> int:
    with _http_client() as http:
        notifier = Notifier(settings, http)
        registrar = make_registrar(settings) if buy else None
        if registrar is not None and not _preflight(registrar, names):
            return _EXIT_CONFIG
        health = settings.healthcheck_url
        watcher = Watcher(
            settings,
            Registry(http),
            notifier,
            registrar=registrar,
            monitor=HealthMonitor(health.get_secret_value(), http) if health else None,
        )
        previous = signal.signal(signal.SIGTERM, _raise_terminated)
        try:
            watcher.run(names)
            _idle()
        except KeyboardInterrupt:
            notifier.send("watcher stopped", "interrupted (SIGINT)")
            return _EXIT_INTERRUPTED
        except _Terminated:
            notifier.send("watcher stopped", "terminated (SIGTERM)")
            return _EXIT_TERMINATED
        finally:
            signal.signal(signal.SIGTERM, previous)
    return 0


def _preflight(registrar: Registrar, names: list[str]) -> bool:
    """Make one Cloudflare call now, so a bad token fails at start instead of at the drop."""
    try:
        registrar.check(names)
    except (cloudflare.AuthenticationError, cloudflare.PermissionDeniedError) as e:
        render.error(
            f"Cloudflare rejected the credentials ({e.status_code}); check CFDW_CF_API_TOKEN and "
            "that the token has Account > Registrar Domains > Edit"
        )
        return False
    except cloudflare.APIError:
        logger.warning("Cloudflare preflight check failed; starting anyway", exc_info=True)
    return True


def _print_registry(registry: Registry, name: str, *, terminal: bool) -> None:
    try:
        record = registry.lookup(name, include_details=True)
    except RegistryError as e:
        if terminal:
            render.info_registry_error(e.reason)
        else:
            print(f"  registry:   lookup failed ({render.terminal_text(e.reason)})")
        return
    if terminal:
        render.info_registry(record)
        return
    if not record.registered:
        print(f"  registry:   not registered ({record.source})")
        return
    status = render.terminal_text(", ".join(record.status) or "no status")
    print(f"  registry:   {status} ({record.source})")
    print(f"  expires:    {record.expires_at}")
    print(f"  changed:    {record.last_changed}")
    print(f"  registrar:  {render.terminal_text(record.registrar or 'unavailable')}")
    print(f"  registered: {record.registered_at or 'unavailable'}")
    print(f"  nameservers: {render.terminal_text(', '.join(record.nameservers) or 'unavailable')}")
    contact = record.registrant
    for label, value in (
        ("name", contact.name if contact else None),
        ("organization", contact.organization if contact else None),
        ("email", contact.email if contact else None),
        ("phone", contact.phone if contact else None),
        ("city", contact.city if contact else None),
        ("region", contact.region if contact else None),
        ("postal code", contact.postal_code if contact else None),
        ("country", contact.country if contact else None),
    ):
        print(f"  registrant {label}: {render.terminal_text(value or 'unavailable')}")


def main() -> None:
    """Entry point for the ``cf-domain-watcher`` script."""
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        sys.exit(app())
    except cloudflare.APIError as e:
        logger.error("Cloudflare API error: %s", e)
        sys.exit(1)


def _load_settings(**overrides: Any) -> Settings | None:
    try:
        return Settings(**overrides)
    except ValidationError as e:
        missing = ", ".join(f"CFDW_{'_'.join(map(str, err['loc'])).upper()}" for err in e.errors())
        render.error(f"Invalid or missing settings: {missing}")
        return None


def _domain_names(domains: tuple[str, ...]) -> list[str]:
    try:
        names = list(dict.fromkeys(normalize_domain(d) for d in domains if d.strip()))
    except ValueError as e:
        render.error(f"Invalid domain name: {e}")
        return []
    if not names:
        render.error("Give at least one domain, e.g. example.com, or set CFDW_DOMAINS")
    return names


def _idle() -> None:
    """Stay alive after every domain is finished so a container restart policy can't retry."""
    logger.warning("all domains finished; idling. Stop the process or container when done.")
    while True:
        time.sleep(_IDLE_SECONDS)


def _http_client() -> httpx.Client:
    return httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS, headers={"User-Agent": _USER_AGENT})

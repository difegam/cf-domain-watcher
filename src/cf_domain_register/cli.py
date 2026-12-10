"""Command-line interface: ``info`` reports on domains, ``watch`` buys them when possible.

Exports ``app`` and ``main``.
"""

import functools
import logging
import sys
import time
from decimal import Decimal
from typing import Final

import cloudflare
import httpx
from cyclopts import App
from pydantic import ValidationError

from cf_domain_register.config import Settings, normalize_domain
from cf_domain_register.notify import Notifier
from cf_domain_register.rdap import fetch_rdap
from cf_domain_register.registrar import decide, make_registrar
from cf_domain_register.watcher import Watcher

__all__: list[str] = ["app", "main"]

_HTTP_TIMEOUT_SECONDS: Final = 20.0
_USER_AGENT: Final = "cf-domain-register"
_EXIT_CONFIG: Final = 2
_EXIT_INTERRUPTED: Final = 130
_IDLE_SECONDS: Final = 86400

logger = logging.getLogger(__name__)

app = App(
    name="cf-domain-register",
    help="Watch domains and register them through Cloudflare when they become available.",
    result_action="return_value",
)


@app.command
def info(*domains: str) -> int:
    """Show registry (RDAP) status and Cloudflare availability and price.

    Parameters
    ----------
    domains
        Domains to look up, e.g. bikefitting.com.
    """
    names = _domain_names(domains)
    settings = _load_settings()
    if settings is None or not names:
        return _EXIT_CONFIG
    with _http_client() as http:
        availability = make_registrar(settings).check(names)
        for name in names:
            print(name)
            try:
                record = fetch_rdap(name, http)
            except httpx.HTTPError as e:
                print(f"  registry:   lookup failed ({e})")
            else:
                if record is None:
                    print("  registry:   not found (deleted / released)")
                else:
                    print(f"  registry:   {', '.join(record.status) or 'no status'}")
                    print(f"  expires:    {record.expires_at}")
                    print(f"  registrar:  {record.registrar}")
            a = availability[name]
            price = f"{a.price} {a.currency}" if a.price is not None else "-"
            decision = decide(a, max_price=settings.max_price, currency=settings.currency)
            print(f"  cloudflare: registrable={a.registrable} tier={a.tier} reason={a.reason}")
            print(f"  price:      {price} (limit {settings.max_price} {settings.currency})")
            print(f"  decision:   {decision}")
    return 0


@app.command
def watch(
    *domains: str,
    max_price: Decimal | None = None,
    dry_run: bool | None = None,
    sandbox: bool | None = None,
) -> int:
    """Watch domains and register each one as soon as it is available within budget.

    Parameters
    ----------
    domains
        Domains to watch, e.g. bikefitting.com.
    max_price
        Override CFDR_MAX_PRICE.
    dry_run
        Override CFDR_DRY_RUN. Use --no-dry-run to arm real purchases.
    sandbox
        Override CFDR_CF_SANDBOX (Cloudflare Registrar sandbox).
    """
    names = _domain_names(domains)
    settings = _load_settings()
    if settings is None or not names:
        return _EXIT_CONFIG
    overrides = {"max_price": max_price, "dry_run": dry_run, "cf_sandbox": sandbox}
    settings = settings.model_copy(update={k: v for k, v in overrides.items() if v is not None})
    mode = "DRY RUN (nothing will be bought)" if settings.dry_run else "ARMED (will buy)"
    logger.warning(
        "watching %s | %s | max %s %s | sandbox=%s",
        ", ".join(names),
        mode,
        settings.max_price,
        settings.currency,
        settings.cf_sandbox,
    )
    with _http_client() as http:
        watcher = Watcher(
            settings,
            make_registrar(settings),
            Notifier(settings, http),
            functools.partial(fetch_rdap, http=http),
        )
        try:
            watcher.run(names)
            _idle()
        except KeyboardInterrupt:
            return _EXIT_INTERRUPTED
    return 0


def main() -> None:
    """Entry point for the ``cf-domain-register`` script."""
    logging.basicConfig(
        stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s"
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    try:
        sys.exit(app())
    except cloudflare.APIError as e:
        logger.error("Cloudflare API error: %s", e)
        sys.exit(1)


def _load_settings() -> Settings | None:
    try:
        return Settings()
    except ValidationError as e:
        missing = ", ".join(f"CFDR_{'_'.join(map(str, err['loc'])).upper()}" for err in e.errors())
        print(f"Invalid or missing settings: {missing}", file=sys.stderr)
        return None


def _domain_names(domains: tuple[str, ...]) -> list[str]:
    try:
        names = list(dict.fromkeys(normalize_domain(d) for d in domains if d.strip()))
    except UnicodeError as e:
        print(f"Invalid domain name: {e}", file=sys.stderr)
        return []
    if not names:
        print("Give at least one domain, e.g. bikefitting.com", file=sys.stderr)
    return names


def _idle() -> None:
    """Stay alive after every domain is finished so a container restart policy can't retry."""
    logger.warning("all domains finished; idling. Stop the process or container when done.")
    while True:
        time.sleep(_IDLE_SECONDS)


def _http_client() -> httpx.Client:
    return httpx.Client(timeout=_HTTP_TIMEOUT_SECONDS, headers={"User-Agent": _USER_AGENT})

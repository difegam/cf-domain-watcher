"""Watch domains in the registry and, optionally, buy them through Cloudflare once they drop.

Exports ``Watcher``. Each ``tick`` follows submitted registrations, checks Cloudflare and buys
when ``decide`` says so (watch mode only), then reads the registry (RDAP/WHOIS) and alerts on
every transition: pending delete, dropped, re-registered, or any other status change.
"""

import logging
import time
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Final

import cloudflare

from cf_domain_watcher.registrar import Decision, decide
from cf_domain_watcher.registry import RegistryError

if TYPE_CHECKING:
    from collections.abc import Callable
    from decimal import Decimal

    from cf_domain_watcher.config import Settings
    from cf_domain_watcher.monitor import HealthMonitor
    from cf_domain_watcher.notify import Notifier
    from cf_domain_watcher.registrar import Availability, Registrar, RegState
    from cf_domain_watcher.registry import Registry, RegistryInfo

__all__: list[str] = ["Watcher"]

_PENDING_DELETE: Final = "pending delete"
_MEDIUM_STATUSES: Final = ("redemption period", "auto renew period")
_PENDING_DELETE_DAYS: Final = 5
_TERMINAL: Final = {
    "succeeded": "bought",
    "failed": "registration failed",
    "action_required": "action required",
}

logger = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Watcher:
    """Poll a set of domains, alert on registry changes and, with a registrar, buy them."""

    def __init__(
        self,
        settings: Settings,
        registry: Registry,
        notifier: Notifier,
        *,
        registrar: Registrar | None = None,
        monitor: HealthMonitor | None = None,
        sleep: Callable[[float], None] = time.sleep,
        now: Callable[[], datetime] = _utcnow,
    ) -> None:
        if registrar is not None and settings.max_price is None:
            raise ValueError("a registrar needs CFDW_MAX_PRICE")
        self._settings = settings
        self._registry = registry
        self._notifier = notifier
        self._registrar = registrar
        self._monitor = monitor
        self._errors: list[str] = []
        self._sleep = sleep
        self._now = now
        self._info: dict[str, RegistryInfo] = {}
        self._interval: dict[str, float] = {}
        self._decision: dict[str, Decision] = {}
        self._submitted: set[str] = set()
        self.done: set[str] = set()

    def run(self, domains: list[str], *, max_ticks: int | None = None) -> None:
        """Tick until every domain is done (or ``max_ticks``), sending alive messages."""
        domains = list(dict.fromkeys(domains))
        self._notifier.send("watcher started", self._startup_summary(domains))
        heartbeat = self._settings.heartbeat_interval
        next_heartbeat = self._now() + timedelta(seconds=heartbeat) if heartbeat else None
        ticks = 0
        while True:
            interval = self.tick(domains)
            self._ping_monitor()
            ticks += 1
            if next_heartbeat is not None and self._now() >= next_heartbeat:
                self._notifier.send("still watching", self._status_summary(domains))
                next_heartbeat = self._now() + timedelta(seconds=heartbeat)
            if self.done.issuperset(domains) or (max_ticks is not None and ticks >= max_ticks):
                return
            logger.info("next check in %.0fs", interval)
            self._sleep(interval)

    def tick(self, domains: list[str]) -> float:
        """Run one pass over the active domains and return the seconds until the next pass."""
        self._errors = []
        active = [d for d in dict.fromkeys(domains) if d not in self.done]
        registrar, max_price = self._registrar, self._settings.max_price
        if registrar is not None and max_price is not None:
            for domain in [d for d in active if d in self._submitted]:
                self._follow(registrar, domain)
            candidates = [d for d in active if d not in self._submitted]
            if candidates:
                self._consider(registrar, max_price, candidates)

        for domain in active:
            self._observe_registry(domain)

        remaining = [d for d in active if d not in self.done]
        return min((self._next_interval(d) for d in remaining), default=0.0)

    def _ping_monitor(self) -> None:
        if self._monitor is None:
            return
        if self._errors:
            self._monitor.failure("; ".join(self._errors))
        else:
            self._monitor.success()

    # Registry -------------------------------------------------------------------------------

    def _observe_registry(self, domain: str) -> None:
        try:
            info = self._registry.lookup(domain)
        except RegistryError:
            logger.exception("%s: registry lookup failed", domain)
            self._errors.append(f"{domain}: registry lookup failed")
            self._interval.setdefault(domain, self._settings.medium_interval)
            return
        previous = self._info.get(domain)
        if previous is not None and previous.registered and not info.registered:
            if not self._announce_drop(domain, previous):
                self._interval[domain] = self._settings.fast_interval
                return
        else:
            self._announce_change(domain, previous, info)
        self._info[domain] = info
        self._interval[domain] = self._interval_for(info)

    def _announce_drop(self, domain: str, previous: RegistryInfo) -> bool:
        confirmed = self._registry.confirm_unregistered(domain)
        if confirmed is False:
            logger.warning("%s: registry says gone but WHOIS disagrees; rechecking", domain)
            return False
        body = f"last registrar: {previous.registrar}; expiry was {previous.expires_at}"
        if confirmed is None:
            body += " (WHOIS confirm unavailable)"
        self._notifier.send(f"DROPPED: {domain} is available to register", body, urgent=True)
        return True

    def _announce_change(
        self, domain: str, previous: RegistryInfo | None, info: RegistryInfo
    ) -> None:
        if not info.registered:
            if previous is None:
                self._notifier.send(f"{domain} is not registered", f"source: {info.source}")
            return
        if previous is not None and not previous.registered:
            self._notifier.send(f"{domain} was registered", _describe(info))
            return
        if previous is not None and _key(previous) == _key(info):
            return
        newly_pending = _PENDING_DELETE in info.status and (
            previous is None or _PENDING_DELETE not in previous.status
        )
        if newly_pending:
            drop = (info.last_changed or self._now()) + timedelta(days=_PENDING_DELETE_DAYS)
            subject = f"PENDING DELETE: {domain} drops around {drop:%Y-%m-%d}"
            self._notifier.send(subject, _describe(info), urgent=True)
        else:
            self._notifier.send(f"{domain}: registry status", _describe(info))

    def _interval_for(self, info: RegistryInfo) -> float:
        s = self._settings
        if not info.registered:
            return s.fast_interval if self._registrar is not None else s.medium_interval
        if _PENDING_DELETE in info.status:
            return s.fast_interval
        expired = info.expires_at is not None and info.expires_at < self._now()
        if expired or any(st in _MEDIUM_STATUSES for st in info.status):
            return s.medium_interval
        return s.slow_interval

    def _next_interval(self, domain: str) -> float:
        if domain in self._submitted:
            return self._settings.fast_interval
        return self._interval.get(domain, self._settings.slow_interval)

    # Cloudflare -----------------------------------------------------------------------------

    def _consider(self, registrar: Registrar, max_price: Decimal, domains: list[str]) -> None:
        try:
            availability = registrar.check(domains)
        except cloudflare.APIError:
            logger.exception("Cloudflare availability check failed")
            self._errors.append("Cloudflare availability check failed")
            return
        for domain in domains:
            a = availability[domain]
            decision = decide(a, max_price=max_price, currency=self._settings.currency)
            logger.info("%s: %s", domain, decision)
            if decision is Decision.BUY and not self._settings.dry_run:
                self._buy(registrar, domain)
            if self._decision.get(domain) != decision:
                self._decision[domain] = decision
                self._notifier.send(f"{domain}: {decision}", self._explain(a, decision))

    def _explain(self, a: Availability, decision: Decision) -> str:
        s = self._settings
        if decision is Decision.UNAVAILABLE:
            return f"not registrable ({a.reason})"
        price = f"{a.price} {a.currency} (limit {s.max_price} {s.currency})"
        if decision is Decision.BUY:
            action = "dry run: would buy" if s.dry_run else "buying now"
            return f"available for {price}; {action}"
        return f"{price}; tier={a.tier}; reason={a.reason}; not buying"

    def _buy(self, registrar: Registrar, domain: str) -> None:
        if domain in self._submitted:
            return
        self._submitted.add(domain)
        try:
            state = registrar.register(domain)
        except cloudflare.APIError:
            logger.exception("%s: registration request failed", domain)
            self._notifier.send(
                f"{domain}: registration outcome unknown",
                "the request errored; following the registration status from now on",
                urgent=True,
            )
            return
        self._handle(domain, state)

    def _follow(self, registrar: Registrar, domain: str) -> None:
        try:
            state = registrar.status(domain)
        except cloudflare.APIError:
            logger.exception("%s: registration status check failed", domain)
            self._errors.append(f"{domain}: Cloudflare status check failed")
            return
        self._handle(domain, state)

    def _handle(self, domain: str, state: RegState) -> None:
        outcome = _TERMINAL.get(state.state)
        if outcome is None:
            logger.info("%s: registration %s", domain, state.state)
            return
        self.done.add(domain)
        detail = state.error or state.context or ""
        self._notifier.send(
            f"{domain}: {outcome}", f"state={state.state} {detail}".strip(), urgent=True
        )

    # Summaries ------------------------------------------------------------------------------

    def _startup_summary(self, domains: list[str]) -> str:
        s = self._settings
        if self._registrar is None:
            mode = "monitor (alerts only)"
        else:
            mode = "watch, dry run" if s.dry_run else "watch, ARMED (will buy)"
        intervals = f"{s.slow_interval:.0f}s / {s.medium_interval:.0f}s / {s.fast_interval:.0f}s"
        return f"domains: {', '.join(domains)}; mode: {mode}; checks every {intervals}"

    def _status_summary(self, domains: list[str]) -> str:
        lines = []
        for domain in domains:
            info = self._info.get(domain)
            if domain in self.done:
                lines.append(f"{domain}: finished")
            elif info is None:
                lines.append(f"{domain}: no registry answer yet")
            else:
                lines.append(f"{domain}: {_describe(info)}")
        return "\n".join(lines)


def _key(info: RegistryInfo) -> str:
    return ",".join(sorted(info.status))


def _describe(info: RegistryInfo) -> str:
    if not info.registered:
        return f"not registered ({info.source})"
    status = ", ".join(info.status) or "none"
    return f"status {status}; expires {info.expires_at}; registrar {info.registrar} ({info.source})"

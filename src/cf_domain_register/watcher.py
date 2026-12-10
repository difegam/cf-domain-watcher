"""Watch domains and register them through Cloudflare once they can be bought within budget.

Exports ``Watcher``. Each ``tick`` reads the registry status (RDAP), checks Cloudflare
availability, buys when ``decide`` says so, and follows submitted registrations to the end.
"""

import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Final

import cloudflare
import httpx

from cf_domain_register.registrar import Decision, decide

if TYPE_CHECKING:
    from cf_domain_register.config import Settings
    from cf_domain_register.notify import Notifier
    from cf_domain_register.rdap import RdapInfo
    from cf_domain_register.registrar import Availability, Registrar, RegState

__all__: list[str] = ["Watcher"]

_DELETED: Final = "deleted"
_FAST_STATUSES: Final = ("pending delete",)
_MEDIUM_STATUSES: Final = ("redemption period", "auto renew period")
_TERMINAL: Final = {
    "succeeded": "bought",
    "failed": "registration failed",
    "action_required": "action required",
}

logger = logging.getLogger(__name__)


class Watcher:
    """Poll a set of domains until each one is bought or finally refused."""

    def __init__(
        self,
        settings: Settings,
        registrar: Registrar,
        notifier: Notifier,
        rdap: Callable[[str], RdapInfo | None],
        *,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._registrar = registrar
        self._notifier = notifier
        self._rdap = rdap
        self._sleep = sleep
        self._status: dict[str, str] = {}
        self._interval: dict[str, float] = {}
        self._decision: dict[str, Decision] = {}
        self._submitted: set[str] = set()
        self.done: set[str] = set()

    def run(self, domains: list[str]) -> None:
        """Tick until every domain is done, sleeping the interval each tick returns."""
        while True:
            interval = self.tick(domains)
            if self.done.issuperset(domains):
                return
            logger.info("next check in %.0fs", interval)
            self._sleep(interval)

    def tick(self, domains: list[str]) -> float:
        """Run one pass over the active domains and return the seconds until the next pass."""
        active = [d for d in dict.fromkeys(domains) if d not in self.done]
        for domain in [d for d in active if d in self._submitted]:
            self._follow(domain)

        candidates = [d for d in active if d not in self._submitted]
        if candidates:
            self._consider(candidates)

        for domain in active:
            self._observe_registry(domain)

        remaining = [d for d in active if d not in self.done]
        return min((self._next_interval(d) for d in remaining), default=0.0)

    def _observe_registry(self, domain: str) -> None:
        try:
            info = self._rdap(domain)
            interval = self._interval_for(info)
        except httpx.HTTPError, ValueError, TypeError, KeyError, AttributeError:
            logger.exception("%s: RDAP lookup failed", domain)
            self._interval.setdefault(domain, self._settings.medium_interval)
            return
        key = _DELETED if info is None else ",".join(sorted(info.status))
        self._interval[domain] = interval
        if self._status.get(domain) != key:
            self._status[domain] = key
            self._notifier.send(f"{domain}: registry status", _describe(info))

    def _interval_for(self, info: RdapInfo | None) -> float:
        s = self._settings
        if info is None or any(st in _FAST_STATUSES for st in info.status):
            return s.fast_interval
        expired = info.expires_at is not None and info.expires_at < datetime.now(UTC)
        if expired or any(st in _MEDIUM_STATUSES for st in info.status):
            return s.medium_interval
        return s.slow_interval

    def _next_interval(self, domain: str) -> float:
        if domain in self._submitted:
            return self._settings.fast_interval
        return self._interval.get(domain, self._settings.slow_interval)

    def _consider(self, domains: list[str]) -> None:
        try:
            availability = self._registrar.check(domains)
        except cloudflare.APIError:
            logger.exception("Cloudflare availability check failed")
            return
        for domain in domains:
            a = availability[domain]
            decision = decide(
                a, max_price=self._settings.max_price, currency=self._settings.currency
            )
            logger.info("%s: %s", domain, decision)
            if decision is Decision.BUY and not self._settings.dry_run:
                self._buy(domain)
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

    def _buy(self, domain: str) -> None:
        if domain in self._submitted:
            return
        self._submitted.add(domain)
        try:
            state = self._registrar.register(domain)
        except cloudflare.APIError:
            logger.exception("%s: registration request failed", domain)
            self._notifier.send(
                f"{domain}: registration outcome unknown",
                "the request errored; following the registration status from now on",
            )
            return
        self._handle(domain, state)

    def _follow(self, domain: str) -> None:
        try:
            state = self._registrar.status(domain)
        except cloudflare.APIError:
            logger.exception("%s: registration status check failed", domain)
            return
        self._handle(domain, state)

    def _handle(self, domain: str, state: RegState) -> None:
        outcome = _TERMINAL.get(state.state)
        if outcome is None:
            logger.info("%s: registration %s", domain, state.state)
            return
        self.done.add(domain)
        detail = state.error or state.context or ""
        self._notifier.send(f"{domain}: {outcome}", f"state={state.state} {detail}".strip())


def _describe(info: RdapInfo | None) -> str:
    if info is None:
        return "not found in the registry (deleted / released)"
    status = ", ".join(info.status) or "none"
    return f"status: {status}; expires: {info.expires_at}; registrar: {info.registrar}"

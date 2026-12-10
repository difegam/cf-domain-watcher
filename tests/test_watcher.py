from datetime import UTC, datetime, timedelta
from decimal import Decimal

import cloudflare
import httpx
import pytest

from cf_domain_watcher.registrar import Availability, RegState
from cf_domain_watcher.registry import RegistryError, RegistryInfo
from cf_domain_watcher.watcher import Watcher

D = "example.com"
_PAST = datetime(2000, 1, 1, tzinfo=UTC)
_FUTURE = datetime(2999, 1, 1, tzinfo=UTC)
_NOW = datetime(2027, 2, 20, 12, 0, tzinfo=UTC)


def _api_error():
    return cloudflare.APIConnectionError(request=httpx.Request("POST", "https://api.test"))


def _info(*status, expires_at=_FUTURE, last_changed=None):
    return RegistryInfo(
        domain=D,
        registered=True,
        status=list(status),
        expires_at=expires_at,
        last_changed=last_changed,
        registrar="Example Registrar",
        source="rdap",
    )


_GONE = RegistryInfo(domain=D, registered=False, source="rdap")


def _available(price="9.77"):
    return Availability(
        domain=D, registrable=True, tier="standard", currency="USD", price=Decimal(price)
    )


_TAKEN = Availability(domain=D, registrable=False, reason="domain_unavailable")


def _state(state):
    return RegState(state=state, completed=state in {"succeeded", "failed"})


class FakeRegistrar:
    def __init__(self, availability=_TAKEN, register=None, statuses=()):
        self.availability = availability
        self._register = register
        self._statuses = list(statuses)
        self.register_calls = 0
        self.status_calls = 0
        self.check_calls = 0

    def check(self, domains):
        self.check_calls += 1
        if isinstance(self.availability, Exception):
            raise self.availability
        return dict.fromkeys(domains, self.availability)

    def register(self, domain):
        self.register_calls += 1
        if isinstance(self._register, Exception):
            raise self._register
        return self._register

    def status(self, domain):
        self.status_calls += 1
        return self._statuses.pop(0)


class FakeRegistry:
    def __init__(self, *results, confirm=True):
        self._queue = list(results)
        self.confirm = confirm
        self.confirm_calls = 0

    def lookup(self, domain):
        result = self._queue.pop(0) if len(self._queue) > 1 else self._queue[0]
        if isinstance(result, Exception):
            raise result
        return result

    def confirm_unregistered(self, domain):
        self.confirm_calls += 1
        return self.confirm


class FakeNotifier:
    def __init__(self, log=None):
        self.messages = []
        self.urgent = []
        self._log = log

    def send(self, subject, body, *, urgent=False):
        self.messages.append(f"{subject} | {body}")
        if urgent:
            self.urgent.append(subject)
        if self._log is not None:
            self._log.append("notify")

    def count(self, text):
        return sum(text in m for m in self.messages)


class FakeClock:
    def __init__(self, start=_NOW):
        self.now = start

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.now += timedelta(seconds=seconds)


class FakeMonitor:
    def __init__(self):
        self.calls = []

    def success(self, message="OK"):
        self.calls.append(("success", message))

    def failure(self, message):
        self.calls.append(("failure", message))


def _watcher(settings_factory, registry, registrar=None, clock=None, monitor=None, **overrides):
    notifier = FakeNotifier()
    clock = clock or FakeClock()
    watcher = Watcher(
        settings_factory(**overrides),
        registry,
        notifier,
        registrar=registrar,
        monitor=monitor,
        sleep=clock.sleep,
        now=clock,
    )
    return watcher, notifier


class TestRegistryStatus:
    def test_status_change_notifies_once(self, settings_factory):
        watcher, notifier = _watcher(settings_factory, FakeRegistry(_info("ok")))
        watcher.tick([D])
        watcher.tick([D])
        assert notifier.count("registry status") == 1

    @pytest.mark.parametrize(
        ("info", "registrar", "expected"),
        [
            (_info("pending delete"), None, 30),
            (_GONE, FakeRegistrar(), 30),
            (_GONE, None, 3600),
            (_info("redemption period"), None, 3600),
            (_info("ok", expires_at=_PAST), None, 3600),
            (_info("ok"), None, 43200),
        ],
        ids=["pending-delete", "gone-watch", "gone-monitor", "redemption", "expired", "active"],
    )
    def test_interval_tiers(self, settings_factory, info, registrar, expected):
        watcher, _ = _watcher(settings_factory, FakeRegistry(info), registrar=registrar)
        assert watcher.tick([D]) == expected


class TestDropAlerts:
    def test_drop_is_urgent_and_sent_once(self, settings_factory):
        registry = FakeRegistry(_info("pending delete"), _GONE)
        watcher, notifier = _watcher(settings_factory, registry)
        for _ in range(3):
            watcher.tick([D])
        assert notifier.count("DROPPED: example.com") == 1
        assert "DROPPED: example.com is available to register" in notifier.urgent
        assert registry.confirm_calls == 1

    def test_drop_held_back_when_whois_disagrees(self, settings_factory):
        registry = FakeRegistry(_info("pending delete"), _GONE, confirm=False)
        watcher, notifier = _watcher(settings_factory, registry)
        watcher.tick([D])
        assert watcher.tick([D]) == 30
        assert notifier.count("DROPPED") == 0

    def test_drop_sent_when_confirm_unavailable(self, settings_factory):
        registry = FakeRegistry(_info("ok"), _GONE, confirm=None)
        watcher, notifier = _watcher(settings_factory, registry)
        watcher.tick([D])
        watcher.tick([D])
        assert notifier.count("WHOIS confirm unavailable") == 1

    def test_first_seen_unregistered(self, settings_factory):
        watcher, notifier = _watcher(settings_factory, FakeRegistry(_GONE))
        watcher.tick([D])
        assert notifier.count("example.com is not registered") == 1
        assert notifier.count("DROPPED") == 0

    def test_pending_delete_estimates_drop_date(self, settings_factory):
        changed = datetime(2027, 2, 18, 9, 0, tzinfo=UTC)
        registry = FakeRegistry(_info("ok"), _info("pending delete", last_changed=changed))
        watcher, notifier = _watcher(settings_factory, registry)
        watcher.tick([D])
        watcher.tick([D])
        assert "PENDING DELETE: example.com drops around 2027-02-23" in notifier.urgent

    def test_reregistration_is_reported(self, settings_factory):
        registry = FakeRegistry(_GONE, _info("ok"))
        watcher, notifier = _watcher(settings_factory, registry)
        watcher.tick([D])
        watcher.tick([D])
        assert notifier.count("example.com was registered") == 1


class TestMonitorMode:
    def test_monitor_never_touches_cloudflare(self, settings_factory):
        watcher, _ = _watcher(settings_factory, FakeRegistry(_GONE), registrar=None)
        watcher.tick([D])
        assert watcher.done == set()

    def test_startup_and_heartbeat(self, settings_factory):
        clock = FakeClock()
        registry = FakeRegistry(_info("ok"))
        watcher, notifier = _watcher(
            settings_factory, registry, clock=clock, heartbeat_interval=86400
        )
        watcher.run([D], max_ticks=3)
        assert notifier.count("watcher started") == 1
        assert notifier.count("monitor") >= 1
        assert notifier.count("still watching") == 1


class TestBuying:
    def test_dry_run_never_registers(self, settings_factory):
        registrar = FakeRegistrar(availability=_available())
        watcher, notifier = _watcher(settings_factory, FakeRegistry(_GONE), registrar=registrar)
        watcher.tick([D])
        assert registrar.register_calls == 0
        assert notifier.count("would buy") == 1

    def test_buy_then_success(self, settings_factory):
        registrar = FakeRegistrar(
            availability=_available(),
            register=_state("in_progress"),
            statuses=[_state("succeeded")],
        )
        watcher, notifier = _watcher(
            settings_factory, FakeRegistry(_GONE), registrar=registrar, dry_run=False
        )
        watcher.tick([D])
        watcher.tick([D])
        assert registrar.register_calls == 1
        assert D in watcher.done
        assert notifier.count("bought") == 1

    def test_register_called_once(self, settings_factory):
        registrar = FakeRegistrar(
            availability=_available(), register=_api_error(), statuses=[_state("in_progress")]
        )
        watcher, _ = _watcher(
            settings_factory, FakeRegistry(_GONE), registrar=registrar, dry_run=False
        )
        watcher.tick([D])
        assert watcher.tick([D]) == 30
        assert registrar.register_calls == 1
        assert registrar.status_calls == 1

    def test_over_limit_no_buy(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(price="20"))
        watcher, notifier = _watcher(
            settings_factory, FakeRegistry(_GONE), registrar=registrar, dry_run=False
        )
        watcher.tick([D])
        watcher.tick([D])
        assert registrar.register_calls == 0
        assert notifier.count("OVER_LIMIT") == 1

    def test_action_required_stops(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("action_required"))
        watcher, notifier = _watcher(
            settings_factory, FakeRegistry(_GONE), registrar=registrar, dry_run=False
        )
        watcher.tick([D])
        assert D in watcher.done
        assert notifier.count("action required") == 1

    def test_duplicate_domains_register_once(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("in_progress"))
        watcher, _ = _watcher(
            settings_factory, FakeRegistry(_GONE), registrar=registrar, dry_run=False
        )
        watcher.tick([D, D])
        assert registrar.register_calls == 1

    def test_buys_before_notifying(self, settings_factory):
        log = []
        registrar = FakeRegistrar(availability=_available(), register=_state("in_progress"))
        original = registrar.register

        def register(domain):
            log.append("register")
            return original(domain)

        registrar.register = register
        clock = FakeClock()
        watcher = Watcher(
            settings_factory(dry_run=False),
            FakeRegistry(_GONE),
            FakeNotifier(log),
            registrar=registrar,
            sleep=clock.sleep,
            now=clock,
        )
        watcher.tick([D])
        assert log[0] == "register"


class TestResilience:
    def test_tick_survives_errors(self, settings_factory):
        registrar = FakeRegistrar(availability=_api_error())
        registry = FakeRegistry(RegistryError(D, "down"))
        watcher, _ = _watcher(settings_factory, registry, registrar=registrar)
        assert watcher.tick([D]) == 3600

    def test_bad_registry_data_does_not_block_buying(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("in_progress"))
        registry = FakeRegistry(RegistryError(D, "garbage"))
        watcher, _ = _watcher(settings_factory, registry, registrar=registrar, dry_run=False)
        assert watcher.tick([D]) == 30
        assert registrar.register_calls == 1

    def test_run_exits_when_all_done(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("succeeded"))
        watcher, _ = _watcher(
            settings_factory, FakeRegistry(_GONE), registrar=registrar, dry_run=False
        )
        watcher.run([D])
        assert watcher.done == {D}


class TestHealthMonitor:
    def test_pings_success_after_a_clean_tick(self, settings_factory):
        monitor = FakeMonitor()
        watcher, _ = _watcher(settings_factory, FakeRegistry(_info("ok")), monitor=monitor)
        watcher.run([D], max_ticks=2)
        assert [kind for kind, _ in monitor.calls] == ["success", "success"]

    def test_pings_failure_when_the_registry_lookup_fails(self, settings_factory):
        monitor = FakeMonitor()
        registry = FakeRegistry(RegistryError(D, "boom"))
        watcher, _ = _watcher(settings_factory, registry, monitor=monitor)
        watcher.run([D], max_ticks=1)
        assert monitor.calls[0][0] == "failure"
        assert D in monitor.calls[0][1]

    def test_pings_failure_when_cloudflare_errors(self, settings_factory):
        monitor = FakeMonitor()
        registrar = FakeRegistrar(availability=_api_error())
        watcher, _ = _watcher(
            settings_factory, FakeRegistry(_info("ok")), registrar=registrar, monitor=monitor
        )
        watcher.run([D], max_ticks=1)
        assert monitor.calls[0][0] == "failure"
        assert "Cloudflare" in monitor.calls[0][1]

    def test_recovers_after_a_failure(self, settings_factory):
        monitor = FakeMonitor()
        registry = FakeRegistry(RegistryError(D, "boom"), _info("ok"))
        watcher, _ = _watcher(settings_factory, registry, monitor=monitor)
        watcher.run([D], max_ticks=2)
        assert [kind for kind, _ in monitor.calls] == ["failure", "success"]

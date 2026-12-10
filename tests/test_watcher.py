from datetime import UTC, datetime
from decimal import Decimal

import cloudflare
import httpx
import pytest

from cf_domain_watcher.rdap import RdapInfo
from cf_domain_watcher.registrar import Availability, RegState
from cf_domain_watcher.watcher import Watcher

D = "example.com"
_PAST = datetime(2000, 1, 1, tzinfo=UTC)
_FUTURE = datetime(2999, 1, 1, tzinfo=UTC)


def _api_error():
    return cloudflare.APIConnectionError(request=httpx.Request("POST", "https://api.test"))


def _info(*status, expires_at=_FUTURE):
    return RdapInfo(
        domain=D, status=list(status), expires_at=expires_at, registrar="Example Registrar"
    )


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

    def check(self, domains):
        if isinstance(self.availability, Exception):
            raise self.availability
        return {d: self.availability for d in domains}

    def register(self, domain):
        self.register_calls += 1
        if isinstance(self._register, Exception):
            raise self._register
        return self._register

    def status(self, domain):
        self.status_calls += 1
        return self._statuses.pop(0)


class FakeNotifier:
    def __init__(self, log=None):
        self.messages = []
        self._log = log

    def send(self, subject, body):
        self.messages.append(f"{subject} | {body}")
        if self._log is not None:
            self._log.append("notify")

    def count(self, text):
        return sum(text in m for m in self.messages)


def _rdap(*results):
    queue = list(results)

    def lookup(domain):
        result = queue.pop(0) if len(queue) > 1 else queue[0]
        if isinstance(result, Exception):
            raise result
        return result

    return lookup


def _watcher(settings_factory, registrar, rdap, **overrides):
    notifier = FakeNotifier()
    watcher = Watcher(
        settings_factory(**overrides), registrar, notifier, rdap, sleep=lambda _s: None
    )
    return watcher, notifier


class TestRegistryStatus:
    def test_status_change_notifies_once(self, settings_factory):
        rdap = _rdap(_info("client transfer prohibited"))
        watcher, notifier = _watcher(settings_factory, FakeRegistrar(), rdap)
        watcher.tick([D])
        watcher.tick([D])
        assert notifier.count("registry status") == 1

    @pytest.mark.parametrize(
        ("info", "expected"),
        [
            (_info("pending delete"), 30),
            (None, 30),
            (_info("redemption period"), 3600),
            (_info("client transfer prohibited", expires_at=_PAST), 3600),
            (_info("client transfer prohibited"), 43200),
        ],
        ids=["pending-delete", "deleted", "redemption", "expired", "active"],
    )
    def test_interval_tiers(self, settings_factory, info, expected):
        watcher, _ = _watcher(settings_factory, FakeRegistrar(), _rdap(info))
        assert watcher.tick([D]) == expected


class TestBuying:
    def test_dry_run_never_registers(self, settings_factory):
        registrar = FakeRegistrar(availability=_available())
        watcher, notifier = _watcher(settings_factory, registrar, _rdap(None))
        watcher.tick([D])
        assert registrar.register_calls == 0
        assert notifier.count("would buy") == 1

    def test_buy_then_success(self, settings_factory):
        registrar = FakeRegistrar(
            availability=_available(),
            register=_state("in_progress"),
            statuses=[_state("succeeded")],
        )
        watcher, notifier = _watcher(settings_factory, registrar, _rdap(None), dry_run=False)
        watcher.tick([D])
        watcher.tick([D])
        assert registrar.register_calls == 1
        assert D in watcher.done
        assert notifier.count("bought") == 1

    def test_register_called_once(self, settings_factory):
        registrar = FakeRegistrar(
            availability=_available(), register=_api_error(), statuses=[_state("in_progress")]
        )
        watcher, _ = _watcher(settings_factory, registrar, _rdap(None), dry_run=False)
        watcher.tick([D])
        assert watcher.tick([D]) == 30
        assert registrar.register_calls == 1
        assert registrar.status_calls == 1

    def test_over_limit_no_buy(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(price="20"))
        watcher, notifier = _watcher(settings_factory, registrar, _rdap(None), dry_run=False)
        watcher.tick([D])
        watcher.tick([D])
        assert registrar.register_calls == 0
        assert notifier.count("OVER_LIMIT") == 1

    def test_action_required_stops(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("action_required"))
        watcher, notifier = _watcher(settings_factory, registrar, _rdap(None), dry_run=False)
        watcher.tick([D])
        assert D in watcher.done
        assert notifier.count("action required") == 1


class TestResilience:
    def test_tick_survives_errors(self, settings_factory):
        registrar = FakeRegistrar(availability=_api_error())
        rdap = _rdap(httpx.ConnectError("down"))
        watcher, _ = _watcher(settings_factory, registrar, rdap)
        assert watcher.tick([D]) == 3600

    def test_run_exits_when_all_done(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("succeeded"))
        watcher, _ = _watcher(settings_factory, registrar, _rdap(None), dry_run=False)
        watcher.run([D])
        assert watcher.done == {D}


class TestReviewFixes:
    def test_duplicate_domains_register_once(self, settings_factory):
        registrar = FakeRegistrar(availability=_available(), register=_state("in_progress"))
        watcher, _ = _watcher(settings_factory, registrar, _rdap(None), dry_run=False)
        watcher.tick([D, D])
        assert registrar.register_calls == 1

    @pytest.mark.parametrize(
        "error",
        [ValueError("not json"), TypeError("naive datetime"), KeyError("eventDate")],
        ids=["json", "type", "key"],
    )
    def test_bad_rdap_data_does_not_block_buying(self, settings_factory, error):
        registrar = FakeRegistrar(availability=_available(), register=_state("in_progress"))
        watcher, _ = _watcher(settings_factory, registrar, _rdap(error), dry_run=False)
        assert watcher.tick([D]) == 30
        assert registrar.register_calls == 1

    def test_buys_before_notifying(self, settings_factory):
        log = []
        registrar = FakeRegistrar(availability=_available(), register=_state("in_progress"))
        original = registrar.register

        def register(domain):
            log.append("register")
            return original(domain)

        registrar.register = register
        notifier = FakeNotifier(log)
        settings = settings_factory(dry_run=False)
        watcher = Watcher(settings, registrar, notifier, _rdap(None), sleep=lambda _s: None)
        watcher.tick([D])
        assert log[0] == "register"

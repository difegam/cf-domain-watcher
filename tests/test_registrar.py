from decimal import Decimal
from types import SimpleNamespace

import pytest

from cf_domain_watcher.registrar import Availability, Decision, Registrar, decide


def _avail(*, registrable=True, tier="standard", reason=None, currency="USD", price="8.57"):
    return Availability(
        domain="a.com",
        registrable=registrable,
        tier=tier,
        reason=reason,
        currency=currency if registrable else None,
        price=Decimal(price) if registrable else None,
    )


def _sdk_domain(name="a.com", cost="8.57"):
    pricing = SimpleNamespace(currency="USD", registration_cost=cost, renewal_cost=cost)
    return SimpleNamespace(
        name=name, registrable=True, tier="standard", reason=None, pricing=pricing
    )


class _FakeResource:
    def __init__(self, domains):
        self.calls = []
        self._domains = domains

    def check(self, *, account_id, domains):
        self.calls.append((account_id, list(domains)))
        return SimpleNamespace(domains=self._domains)


class TestDecide:
    @pytest.mark.parametrize(
        ("availability", "expected"),
        [
            (_avail(), Decision.BUY),
            (_avail(price="10"), Decision.BUY),
            (_avail(price="10.01"), Decision.OVER_LIMIT),
            (_avail(currency="EUR"), Decision.CURRENCY_MISMATCH),
            (_avail(tier="premium"), Decision.PREMIUM),
            (_avail(tier=None), Decision.UNKNOWN_TIER),
            (_avail(registrable=False, tier=None, reason="domain_premium"), Decision.PREMIUM),
            (
                _avail(registrable=False, tier=None, reason="domain_unavailable"),
                Decision.UNAVAILABLE,
            ),
        ],
        ids=[
            "cheap",
            "at-limit",
            "over-limit",
            "currency",
            "premium-tier",
            "no-tier",
            "premium-reason",
            "taken",
        ],
    )
    def test_decision(self, availability, expected):
        assert decide(availability, max_price=Decimal(10), currency="USD") is expected


class TestRegistrarCheck:
    def test_maps_sdk_response(self):
        resource = _FakeResource([_sdk_domain()])
        client = SimpleNamespace(registrar=resource)
        registrar = Registrar(client, account_id="acc", sandbox=False, years=1, auto_renew=True)
        result = registrar.check(["a.com"])
        assert result["a.com"].price == Decimal("8.57")
        assert result["a.com"].currency == "USD"
        assert result["a.com"].tier == "standard"
        assert resource.calls == [("acc", ["a.com"])]

    @pytest.mark.parametrize("cost", ["NaN", "Infinity", "n/a"], ids=["nan", "inf", "garbage"])
    def test_unusable_price_is_over_limit(self, cost):
        resource = _FakeResource([_sdk_domain(cost=cost)])
        registrar = Registrar(
            SimpleNamespace(registrar=resource),
            account_id="acc",
            sandbox=False,
            years=1,
            auto_renew=True,
        )
        availability = registrar.check(["a.com"])["a.com"]
        assert availability.price is None
        assert decide(availability, max_price=Decimal(15), currency="USD") is Decision.OVER_LIMIT

    def test_missing_domain_is_unavailable(self):
        client = SimpleNamespace(registrar=_FakeResource([]))
        registrar = Registrar(client, account_id="acc", sandbox=False, years=1, auto_renew=True)
        assert registrar.check(["b.com"])["b.com"].registrable is False

    def test_sandbox_uses_sandbox_resource(self):
        live, sandbox = _FakeResource([]), _FakeResource([])
        client = SimpleNamespace(registrar=live, registrar_sandbox=sandbox)
        Registrar(client, account_id="acc", sandbox=True, years=1, auto_renew=True).check(["a.com"])
        assert live.calls == []
        assert sandbox.calls == [("acc", ["a.com"])]

    def test_chunks_requests_of_twenty(self):
        resource = _FakeResource([])
        client = SimpleNamespace(registrar=resource)
        domains = [f"d{i}.com" for i in range(25)]
        Registrar(client, account_id="acc", sandbox=False, years=1, auto_renew=True).check(domains)
        assert [len(call[1]) for call in resource.calls] == [20, 5]


class TestRegistrarRegister:
    def test_register_uses_buy_client_async_and_maps_state(self):
        calls = []

        def create(**kwargs):
            calls.append(kwargs)
            return SimpleNamespace(
                state="pending", completed=False, error=None, context={"domain_name": "a.com"}
            )

        buyer = SimpleNamespace(
            registrar=SimpleNamespace(registrations=SimpleNamespace(create=create))
        )
        registrar = Registrar(
            SimpleNamespace(registrar=SimpleNamespace()),
            account_id="acc",
            sandbox=False,
            years=2,
            auto_renew=True,
            buy_client=buyer,
        )
        state = registrar.register("a.com")
        assert calls == [
            {
                "account_id": "acc",
                "domain_name": "a.com",
                "years": 2,
                "auto_renew": True,
                "prefer": "respond-async",
            }
        ]
        assert state.state == "pending"
        assert state.completed is False

    def test_status_maps_error_message(self):
        def get(domain, *, account_id):
            return SimpleNamespace(
                state="failed", completed=True, error=SimpleNamespace(message="boom"), context=None
            )

        api = SimpleNamespace(registration_status=SimpleNamespace(get=get))
        registrar = Registrar(
            SimpleNamespace(registrar=api),
            account_id="acc",
            sandbox=False,
            years=1,
            auto_renew=True,
        )
        assert registrar.status("a.com").error == "boom"

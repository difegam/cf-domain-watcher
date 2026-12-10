from decimal import Decimal

import pytest

from cf_domain_register.config import Settings, normalize_domain


class TestSettings:
    def test_reads_env_and_applies_defaults(self, monkeypatch):
        monkeypatch.setenv("CFDR_CF_API_TOKEN", "tok")
        monkeypatch.setenv("CFDR_CF_ACCOUNT_ID", "acc")
        monkeypatch.setenv("CFDR_MAX_PRICE", "12.50")
        s = Settings(_env_file=None)
        assert s.max_price == Decimal("12.50")
        assert s.dry_run is True
        assert s.cf_sandbox is False
        assert s.currency == "USD"
        assert (s.slow_interval, s.medium_interval, s.fast_interval) == (43200, 3600, 30)
        assert s.cf_api_token.get_secret_value() == "tok"


class TestNormalizeDomain:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (" BikeFitting.COM. ", "bikefitting.com"),
            ("a.io", "a.io"),
            ("Bücher.de", "xn--bcher-kva.de"),
        ],
        ids=["messy", "clean", "idn"],
    )
    def test_normalizes(self, raw, expected):
        assert normalize_domain(raw) == expected

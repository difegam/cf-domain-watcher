from decimal import Decimal

import pytest

from cf_domain_watcher.config import Settings, normalize_domain


class TestSettings:
    def test_reads_env_and_applies_defaults(self, monkeypatch):
        monkeypatch.setenv("CFDW_CF_API_TOKEN", "tok")
        monkeypatch.setenv("CFDW_CF_ACCOUNT_ID", "acc")
        monkeypatch.setenv("CFDW_MAX_PRICE", "12.50")
        s = Settings(_env_file=None)
        assert s.max_price == Decimal("12.50")
        assert s.dry_run is True
        assert s.cf_sandbox is False
        assert s.currency == "USD"
        assert (s.slow_interval, s.medium_interval, s.fast_interval) == (43200, 3600, 30)
        assert s.cf_api_token is not None
        assert s.cf_api_token.get_secret_value() == "tok"


class TestNormalizeDomain:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (" Example.COM. ", "example.com"),
            ("a.io", "a.io"),
            ("Bücher.de", "xn--bcher-kva.de"),
        ],
        ids=["messy", "clean", "idn"],
    )
    def test_normalizes(self, raw, expected):
        assert normalize_domain(raw) == expected


class TestOptionalSettings:
    def test_cloudflare_settings_are_optional(self, monkeypatch):
        for name in ("CFDW_CF_API_TOKEN", "CFDW_CF_ACCOUNT_ID", "CFDW_MAX_PRICE"):
            monkeypatch.delenv(name, raising=False)
        s = Settings(_env_file=None)
        assert s.cf_api_token is None
        assert s.max_price is None
        assert s.missing_for_purchase() == [
            "CFDW_CF_API_TOKEN",
            "CFDW_CF_ACCOUNT_ID",
            "CFDW_MAX_PRICE",
        ]

    def test_email_recipients_split_on_commas(self):
        s = Settings(_env_file=None, email_to=" a@x.io, b@x.io ,")
        assert s.email_recipients() == ["a@x.io", "b@x.io"]

    def test_heartbeat_defaults_to_weekly(self):
        assert Settings(_env_file=None).heartbeat_interval == 604800

    def test_empty_values_count_as_unset(self, monkeypatch):
        monkeypatch.setenv("CFDW_CF_API_TOKEN", "")
        monkeypatch.setenv("CFDW_MAX_PRICE", "")
        monkeypatch.setenv("CFDW_SMTP_PORT", "")
        s = Settings(_env_file=None)
        assert s.cf_api_token is None
        assert s.max_price is None
        assert s.smtp_port == 587

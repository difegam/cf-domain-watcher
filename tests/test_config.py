from decimal import Decimal

import pytest
from pydantic import ValidationError
from pydantic_settings import SettingsError

from cf_domain_watcher.config import Settings, normalize_domain


class TestSettings:
    def test_reads_env_and_applies_defaults(self, monkeypatch):
        monkeypatch.setenv("CFDW_CF_API_TOKEN", "tok")
        monkeypatch.setenv("CFDW_CF_ACCOUNT_ID", "0123456789abcdef0123456789abcdef")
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

    def test_email_to_splits_on_commas(self):
        s = Settings(_env_file=None, email_to=" a@x.io, b@x.io ,")
        assert s.email_to == ["a@x.io", "b@x.io"]

    def test_email_to_reads_comma_separated_env(self, monkeypatch):
        monkeypatch.setenv("CFDW_EMAIL_TO", "a@x.io,b@x.io")
        assert Settings(_env_file=None).email_to == ["a@x.io", "b@x.io"]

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


class TestConstraints:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"max_price": Decimal(0)},
            {"max_price": Decimal(-1)},
            {"max_price": Decimal("NaN")},
            {"max_price": Decimal("Infinity")},
            {"smtp_port": 0},
            {"smtp_port": 70000},
            {"currency": "US"},
            {"fast_interval": float("inf")},
            {"heartbeat_interval": float("nan")},
        ],
        ids=[
            "price-zero",
            "price-negative",
            "price-nan",
            "price-inf",
            "port-zero",
            "port-too-high",
            "currency-short",
            "interval-inf",
            "heartbeat-nan",
        ],
    )
    def test_rejects(self, overrides):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, **overrides)

    def test_currency_is_normalised(self):
        assert Settings(_env_file=None, currency=" usd ").currency == "USD"


class TestTypedFields:
    @pytest.mark.parametrize("value", ["acc", "0123456789abcdef0123456789abcde", "g" * 32])
    def test_rejects_bad_account_id(self, value):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, cf_account_id=value)

    def test_account_id_is_lower_cased(self):
        s = Settings(_env_file=None, cf_account_id=" 0123456789ABCDEF0123456789ABCDEF ")
        assert s.cf_account_id == "0123456789abcdef0123456789abcdef"

    @pytest.mark.parametrize("url", ["ntfy.sh/topic", "ftp://x.io/t", "not a url"])
    def test_rejects_bad_notify_url(self, url):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, notify_url=url)

    def test_notify_url_is_secret(self):
        s = Settings(_env_file=None, notify_url="https://hooks.slack.com/services/T/B/s3cr3t")
        assert s.notify_url is not None
        assert "s3cr3t" not in repr(s)
        assert s.notify_url.get_secret_value().host == "hooks.slack.com"

    @pytest.mark.parametrize("value", ["not-an-email", "a@", "a@x.io,nope"])
    def test_rejects_bad_email_to(self, value):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, email_to=value)

    def test_email_from_keeps_display_name(self):
        assert Settings(_env_file=None, email_from="Watcher <w@x.io>").email_from == (
            "Watcher <w@x.io>"
        )

    @pytest.mark.parametrize("value", ["nope", "Watcher <nope>"])
    def test_rejects_bad_email_from(self, value):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, email_from=value)


class TestDomains:
    def test_splits_and_normalises(self):
        s = Settings(_env_file=None, domains=" Example.COM, b.de ,")
        assert s.domains == ["example.com", "b.de"]

    def test_reads_comma_separated_env(self, monkeypatch):
        monkeypatch.setenv("CFDW_DOMAINS", "a.com,b.de")
        assert Settings(_env_file=None).domains == ["a.com", "b.de"]

    def test_defaults_to_empty(self, monkeypatch):
        monkeypatch.delenv("CFDW_DOMAINS", raising=False)
        assert Settings(_env_file=None).domains == []

    def test_rejects_bad_entry(self):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, domains="a.com,foo bar.com")


class TestSecretFiles:
    @pytest.fixture(autouse=True)
    def _clean_env(self, monkeypatch):
        monkeypatch.chdir("/")
        for name in ("CFDW_CF_API_TOKEN", "CFDW_CF_API_TOKEN_FILE", "CFDW_SMTP_PASSWORD_FILE"):
            monkeypatch.delenv(name, raising=False)

    @pytest.fixture
    def empty_dir(self, tmp_path):
        directory = tmp_path / "secrets"
        directory.mkdir()
        return directory

    def test_reads_token_from_file_variable(self, monkeypatch, tmp_path, empty_dir):
        token = tmp_path / "token"
        token.write_text("from-file\n")
        monkeypatch.setenv("CFDW_CF_API_TOKEN_FILE", str(token))
        s = Settings(_env_file=None, _secrets_dir=empty_dir)
        assert s.cf_api_token is not None
        assert s.cf_api_token.get_secret_value() == "from-file"

    def test_reads_other_secret_fields(self, monkeypatch, tmp_path, empty_dir):
        secret = tmp_path / "smtp"
        secret.write_text("hunter2")
        monkeypatch.setenv("CFDW_SMTP_PASSWORD_FILE", str(secret))
        s = Settings(_env_file=None, _secrets_dir=empty_dir)
        assert s.smtp_password is not None
        assert s.smtp_password.get_secret_value() == "hunter2"

    def test_reads_docker_secrets_dir(self, tmp_path):
        (tmp_path / "cfdw_cf_api_token").write_text("from-secrets-dir\n")
        s = Settings(_env_file=None, _secrets_dir=tmp_path)
        assert s.cf_api_token is not None
        assert s.cf_api_token.get_secret_value() == "from-secrets-dir"

    def test_env_beats_file_beats_secrets_dir(self, monkeypatch, tmp_path):
        (tmp_path / "cfdw_cf_api_token").write_text("dir")
        file = tmp_path / "file"
        file.write_text("file")
        monkeypatch.setenv("CFDW_CF_API_TOKEN_FILE", str(file))
        from_file = Settings(_env_file=None, _secrets_dir=tmp_path)
        assert from_file.cf_api_token is not None
        assert from_file.cf_api_token.get_secret_value() == "file"
        monkeypatch.setenv("CFDW_CF_API_TOKEN", "env")
        from_env = Settings(_env_file=None, _secrets_dir=tmp_path)
        assert from_env.cf_api_token is not None
        assert from_env.cf_api_token.get_secret_value() == "env"

    def test_missing_file_names_the_variable(self, monkeypatch, tmp_path):
        monkeypatch.setenv("CFDW_CF_API_TOKEN_FILE", str(tmp_path / "absent"))
        with pytest.raises(SettingsError, match="CFDW_CF_API_TOKEN_FILE"):
            Settings(_env_file=None)

    def test_empty_file_is_rejected(self, monkeypatch, tmp_path):
        empty = tmp_path / "empty"
        empty.write_text("\n")
        monkeypatch.setenv("CFDW_CF_API_TOKEN_FILE", str(empty))
        with pytest.raises(SettingsError, match="empty"):
            Settings(_env_file=None)


class TestHealthcheckUrl:
    def test_is_optional_and_secret(self, monkeypatch):
        monkeypatch.delenv("CFDW_HEALTHCHECK_URL", raising=False)
        assert Settings(_env_file=None).healthcheck_url is None
        s = Settings(_env_file=None, healthcheck_url="https://hc-ping.com/uuid-123")
        assert s.healthcheck_url is not None
        assert "uuid-123" not in repr(s)

    def test_rejects_a_non_url(self):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, healthcheck_url="hc-ping.com/uuid")

    def test_can_come_from_a_file(self, monkeypatch, tmp_path):
        monkeypatch.chdir("/")
        file = tmp_path / "hc"
        file.write_text("https://hc-ping.com/from-file\n")
        monkeypatch.setenv("CFDW_HEALTHCHECK_URL_FILE", str(file))
        s = Settings(_env_file=None)
        assert s.healthcheck_url is not None
        assert s.healthcheck_url.get_secret_value().path == "/from-file"

import contextlib
from decimal import Decimal

import pytest

from cf_domain_register import cli


@pytest.fixture
def env(monkeypatch):
    monkeypatch.chdir("/")  # keep a developer's .env out of the test
    monkeypatch.setenv("CFDR_CF_API_TOKEN", "tok")
    monkeypatch.setenv("CFDR_CF_ACCOUNT_ID", "acc")
    monkeypatch.setenv("CFDR_MAX_PRICE", "15")
    monkeypatch.setenv("CFDR_DRY_RUN", "true")


class _FakeWatcher:
    captured = []

    def __init__(self, settings, registrar, notifier, rdap, **_kwargs):
        _FakeWatcher.captured.append((settings, rdap))

    def run(self, domains):
        _FakeWatcher.captured.append(domains)


class TestCli:
    def test_help_lists_commands(self, capsys):
        with contextlib.suppress(SystemExit):
            cli.app(["--help"])
        out = capsys.readouterr().out
        assert "info" in out
        assert "watch" in out

    def test_watch_flags_override_settings(self, env, monkeypatch):
        _FakeWatcher.captured = []
        monkeypatch.setattr(cli, "Watcher", _FakeWatcher)
        monkeypatch.setattr(cli, "make_registrar", lambda _settings: object())
        monkeypatch.setattr(cli, "_idle", lambda: _FakeWatcher.captured.append("idle"))
        result = cli.app(
            ["watch", " BikeFitting.com ", "bikefitting.com", "--no-dry-run", "--max-price", "9"]
        )
        settings, _rdap = _FakeWatcher.captured[0]
        assert settings.dry_run is False
        assert settings.max_price == Decimal("9")
        assert _FakeWatcher.captured[1] == ["bikefitting.com"]
        assert _FakeWatcher.captured[2] == "idle"
        assert result == 0

    def test_missing_settings_exit_code_2(self, monkeypatch, capsys):
        monkeypatch.chdir("/")
        for name in ("CFDR_CF_API_TOKEN", "CFDR_CF_ACCOUNT_ID", "CFDR_MAX_PRICE"):
            monkeypatch.delenv(name, raising=False)
        assert cli.app(["watch", "a.com"]) == 2
        assert "CFDR_CF_API_TOKEN" in capsys.readouterr().err

    def test_watch_without_domains_exit_code_2(self, env, capsys):
        assert cli.app(["watch"]) == 2
        assert "domain" in capsys.readouterr().err

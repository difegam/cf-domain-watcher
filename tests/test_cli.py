import contextlib
import os
import signal
import time
from decimal import Decimal
from io import StringIO

import cloudflare
import httpx
import pytest
from rich.console import Console

from cf_domain_watcher import cli, render
from cf_domain_watcher.registrar import Availability
from cf_domain_watcher.registry import RegistrantContact, RegistryError, RegistryInfo

_CF_VARS = ("CFDW_CF_API_TOKEN", "CFDW_CF_ACCOUNT_ID", "CFDW_MAX_PRICE")


@pytest.fixture
def no_cf_env(monkeypatch):
    monkeypatch.chdir("/")  # keep a developer's .env out of the test
    for name in _CF_VARS:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def env(no_cf_env, monkeypatch):
    monkeypatch.setenv("CFDW_CF_API_TOKEN", "tok")
    monkeypatch.setenv("CFDW_CF_ACCOUNT_ID", "0123456789abcdef0123456789abcdef")
    monkeypatch.setenv("CFDW_MAX_PRICE", "15")
    monkeypatch.setenv("CFDW_DRY_RUN", "true")


class _FakeRegistrar:
    def __init__(self, error=None):
        self.error = error
        self.checked = []

    def check(self, domains):
        self.checked.append(list(domains))
        if self.error is not None:
            raise self.error
        return {}


class _FakeWatcher:
    captured = []

    def __init__(self, settings, registry, notifier, *, registrar=None, **_kwargs):
        _FakeWatcher.captured.append((settings, registrar))

    def run(self, domains):
        _FakeWatcher.captured.append(domains)


class _FakeRegistry:
    def __init__(self, http):
        pass

    def lookup(self, domain, *, include_details=False):
        return RegistryInfo(domain=domain, registered=False, source="whois")


@pytest.fixture
def fakes(monkeypatch):
    _FakeWatcher.captured = []
    monkeypatch.setattr(cli, "Watcher", _FakeWatcher)
    monkeypatch.setattr(cli, "Registry", _FakeRegistry)
    monkeypatch.setattr(cli, "make_registrar", lambda _settings: _FakeRegistrar())
    monkeypatch.setattr(cli, "_idle", lambda: _FakeWatcher.captured.append("idle"))


class TestHelp:
    def test_help_lists_commands(self, capsys):
        with contextlib.suppress(SystemExit):
            cli.app(["--help"])
        out = capsys.readouterr().out
        for command in ("info", "monitor", "watch"):
            assert command in out


class TestWatch:
    def test_flags_override_settings(self, env, fakes):
        result = cli.app(
            ["watch", " Example.com ", "example.com", "--no-dry-run", "--max-price", "9"]
        )
        settings, registrar = _FakeWatcher.captured[0]
        assert settings.dry_run is False
        assert settings.max_price == Decimal(9)
        assert isinstance(registrar, _FakeRegistrar)
        assert _FakeWatcher.captured[1] == ["example.com"]
        assert _FakeWatcher.captured[2] == "idle"
        assert result == 0

    def test_missing_cloudflare_settings_exit_code_2(self, no_cf_env, fakes, capsys):
        assert cli.app(["watch", "a.com"]) == 2
        err = capsys.readouterr().err
        assert "CFDW_CF_API_TOKEN" in err
        assert _FakeWatcher.captured == []

    @pytest.mark.parametrize("value", ["-5", "0"], ids=["negative", "zero"])
    def test_invalid_override_exit_code_2(self, env, fakes, capsys, value):
        assert cli.app(["watch", "a.com", "--max-price", value]) == 2
        assert "CFDW_MAX_PRICE" in capsys.readouterr().err
        assert _FakeWatcher.captured == []

    @pytest.mark.parametrize("name", ["a.com\r\nx", "foo bar.com", "a_b.com"])
    def test_invalid_domain_exit_code_2(self, env, fakes, capsys, name):
        assert cli.app(["watch", name]) == 2
        assert "Invalid domain name" in capsys.readouterr().err
        assert _FakeWatcher.captured == []

    def test_without_domains_exit_code_2(self, env, capsys):
        assert cli.app(["watch"]) == 2
        assert "domain" in capsys.readouterr().err


class TestDomainsSetting:
    def test_monitor_uses_cfdw_domains(self, no_cf_env, fakes, monkeypatch):
        monkeypatch.setenv("CFDW_DOMAINS", "a.com, b.de")
        assert cli.app(["monitor"]) == 0
        assert _FakeWatcher.captured[1] == ["a.com", "b.de"]

    def test_arguments_beat_cfdw_domains(self, no_cf_env, fakes, monkeypatch):
        monkeypatch.setenv("CFDW_DOMAINS", "a.com")
        assert cli.app(["monitor", "z.de"]) == 0
        assert _FakeWatcher.captured[1] == ["z.de"]

    def test_no_domains_anywhere_mentions_the_setting(self, no_cf_env, fakes, monkeypatch, capsys):
        monkeypatch.delenv("CFDW_DOMAINS", raising=False)
        assert cli.app(["monitor"]) == 2
        assert "CFDW_DOMAINS" in capsys.readouterr().err


def _status_error(cls, status):
    response = httpx.Response(status, request=httpx.Request("GET", "https://api.test"))
    return cls("nope", response=response, body=None)


class TestPreflight:
    def test_checks_the_domains_before_watching(self, env, fakes, monkeypatch):
        registrar = _FakeRegistrar()
        monkeypatch.setattr(cli, "make_registrar", lambda _settings: registrar)
        assert cli.app(["watch", "a.com", "b.de"]) == 0
        assert registrar.checked == [["a.com", "b.de"]]

    @pytest.mark.parametrize(
        ("error_cls", "status"),
        [(cloudflare.AuthenticationError, 401), (cloudflare.PermissionDeniedError, 403)],
        ids=["401", "403"],
    )
    def test_bad_token_exits_2_without_watching(
        self, env, fakes, monkeypatch, capsys, error_cls, status
    ):
        error = _status_error(error_cls, status)
        monkeypatch.setattr(cli, "make_registrar", lambda _settings: _FakeRegistrar(error))
        assert cli.app(["watch", "a.com"]) == 2
        assert "CFDW_CF_API_TOKEN" in capsys.readouterr().err
        assert _FakeWatcher.captured == []

    def test_network_error_does_not_block_startup(self, env, fakes, monkeypatch):
        error = cloudflare.APIConnectionError(request=httpx.Request("GET", "https://api.test"))
        monkeypatch.setattr(cli, "make_registrar", lambda _settings: _FakeRegistrar(error))
        assert cli.app(["watch", "a.com"]) == 0
        assert _FakeWatcher.captured[1] == ["a.com"]


class TestShutdown:
    @pytest.fixture
    def notices(self, monkeypatch):
        sent = []

        class _Notifier:
            def __init__(self, *_args):
                pass

            def send(self, subject, body, *, urgent=False):
                sent.append(subject)

        monkeypatch.setattr(cli, "Notifier", _Notifier)
        return sent

    def test_sigterm_sends_a_stopped_alert_and_exits_143(
        self, no_cf_env, fakes, notices, monkeypatch
    ):
        def run(_self, _domains):
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(5)

        monkeypatch.setattr(_FakeWatcher, "run", run)
        assert cli.app(["monitor", "a.com"]) == 143
        assert notices == ["watcher stopped"]

    def test_sigint_also_sends_a_stopped_alert(self, no_cf_env, fakes, notices, monkeypatch):
        def run(_self, _domains):
            raise KeyboardInterrupt

        monkeypatch.setattr(_FakeWatcher, "run", run)
        assert cli.app(["monitor", "a.com"]) == 130
        assert notices == ["watcher stopped"]

    def test_previous_sigterm_handler_is_restored(self, no_cf_env, fakes, notices):
        before = signal.getsignal(signal.SIGTERM)
        cli.app(["monitor", "a.com"])
        assert signal.getsignal(signal.SIGTERM) is before


class TestMonitor:
    def test_runs_without_cloudflare(self, no_cf_env, fakes):
        assert cli.app(["monitor", "example.de"]) == 0
        _settings, registrar = _FakeWatcher.captured[0]
        assert registrar is None
        assert _FakeWatcher.captured[1] == ["example.de"]


class TestInfo:
    def test_registry_only_without_cloudflare(self, no_cf_env, fakes, capsys):
        assert cli.app(["info", "example.de"]) == 0
        out = capsys.readouterr().out
        assert "not registered (whois)" in out
        assert "cloudflare: not configured" in out

    def test_redirected_output_keeps_original_format_with_force_color(
        self, no_cf_env, fakes, monkeypatch, capsys
    ):
        monkeypatch.setenv("FORCE_COLOR", "1")
        assert cli.app(["info", "example.de"]) == 0
        assert capsys.readouterr().out == (
            "example.de\n"
            "  registry:   not registered (whois)\n"
            "  cloudflare: not configured (set CFDW_CF_* and CFDW_MAX_PRICE)\n"
        )

    def test_redirected_registered_output_keeps_original_format(self, env, monkeypatch, capsys):
        class _Registry:
            def __init__(self, _http):
                pass

            def lookup(self, domain, *, include_details=False):
                return RegistryInfo(
                    domain=domain,
                    registered=True,
                    status=["active"],
                    registrar="Example",
                    registrant=RegistrantContact(name="Alice"),
                    source="rdap",
                )

        class _Registrar:
            def check(self, domains):
                return {
                    domain: Availability(
                        domain=domain, registrable=True, tier="standard", currency="USD", price=10
                    )
                    for domain in domains
                }

        monkeypatch.setattr(cli, "Registry", _Registry)
        monkeypatch.setattr(cli, "make_registrar", lambda _settings: _Registrar())
        assert cli.app(["info", "a.com"]) == 0
        assert capsys.readouterr().out == (
            "a.com\n"
            "  registry:   active (rdap)\n"
            "  expires:    None\n"
            "  changed:    None\n"
            "  registrar:  Example\n"
            "  registered: unavailable\n"
            "  nameservers: unavailable\n"
            "  registrant name: Alice\n"
            "  registrant organization: unavailable\n"
            "  registrant email: unavailable\n"
            "  registrant phone: unavailable\n"
            "  registrant city: unavailable\n"
            "  registrant region: unavailable\n"
            "  registrant postal code: unavailable\n"
            "  registrant country: unavailable\n"
            "  cloudflare: registrable=True tier=standard reason=None\n"
            "  price:      10 USD (limit 15 USD)\n"
            "  decision:   BUY\n"
        )

    def test_terminal_groups_multiple_domains_and_purchase_details(self, env, fakes, monkeypatch):
        class _TerminalBuffer(StringIO):
            def isatty(self):
                return True

        class _Registrar:
            def check(self, domains):
                return {
                    domain: Availability(
                        domain=domain,
                        registrable=True,
                        tier="standard",
                        currency="USD",
                        price=Decimal(10),
                    )
                    for domain in domains
                }

        output = _TerminalBuffer()
        console = Console(file=output, force_terminal=True, color_system="standard", record=True)
        monkeypatch.setattr(render, "_stdout_console", console)
        monkeypatch.setattr(cli, "make_registrar", lambda _settings: _Registrar())
        assert cli.app(["info", "a.com", "b.com"]) == 0
        text = console.export_text()
        assert text.index("a.com") < text.index("b.com")
        assert text.count("Registry") == 2
        assert text.count("Cloudflare") == 2
        assert text.count("not registered (whois)") == 2
        assert text.count("BUY") == 2
        assert text.count("10 USD (limit 15 USD)") == 2
        assert output.getvalue().count("\x1b[32mBUY\x1b[0m") == 2

    def test_terminal_registry_error_and_unconfigured_cloudflare(self, no_cf_env, monkeypatch):
        class _TerminalBuffer(StringIO):
            def isatty(self):
                return True

        class _Registry:
            def __init__(self, _http):
                pass

            def lookup(self, domain, *, include_details=False):
                raise RegistryError(domain, "rate limited")

        output = _TerminalBuffer()
        console = Console(file=output, force_terminal=True, color_system="standard", record=True)
        monkeypatch.setattr(render, "_stdout_console", console)
        monkeypatch.setattr(cli, "Registry", _Registry)
        assert cli.app(["info", "example.com"]) == 0
        text = console.export_text()
        assert "lookup failed (rate limited)" in text
        assert "not registered" not in text
        assert "not configured (set CFDW_CF_* and CFDW_MAX_PRICE)" in text
        assert "\x1b[31mlookup failed (rate limited)\x1b[0m" in output.getvalue()

    def test_rdap_details_flow_to_info(self, no_cf_env, monkeypatch, capsys):
        requests = []

        def handler(request):
            requests.append(str(request.url))
            if request.url.host == "data.iana.org":
                return httpx.Response(
                    200, json={"services": [[["com"], ["https://rdap.example/"]]]}
                )
            return httpx.Response(
                200,
                json={
                    "events": [
                        {"eventAction": "registration", "eventDate": "2020-01-02T00:00:00Z"}
                    ],
                    "nameservers": [{"ldhName": "ns.example.com"}],
                    "entities": [
                        {
                            "roles": ["registrant"],
                            "vcardArray": ["vcard", [["fn", {}, "text", "Example Person"]]],
                        }
                    ],
                },
            )

        monkeypatch.setattr(
            cli, "_http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler))
        )
        assert cli.app(["info", "example.com"]) == 0
        out = capsys.readouterr().out
        assert "registered: 2020-01-02 00:00:00+00:00" in out
        assert "nameservers: ns.example.com" in out
        assert "registrant name: Example Person" in out
        assert requests == [
            "https://data.iana.org/rdap/dns.json",
            "https://rdap.example/domain/example.com",
        ]

    def test_registered_output_includes_details_safely(self, no_cf_env, monkeypatch, capsys):
        class _Registry:
            def __init__(self, _http):
                pass

            def lookup(self, domain, *, include_details=False):
                assert include_details is True
                return RegistryInfo(
                    domain=domain,
                    registered=True,
                    status=["active"],
                    registrar="Example Registrar",
                    registered_at="2020-01-02T00:00:00Z",
                    nameservers=["ns1.example.com", "ns2.example.com"],
                    registrant=RegistrantContact(
                        name="Example\nPerson", email="person@example.com", country="NL"
                    ),
                    source="rdap",
                )

        monkeypatch.setattr(cli, "Registry", _Registry)
        assert cli.app(["info", "example.com"]) == 0
        out = capsys.readouterr().out
        assert "registered: 2020-01-02 00:00:00+00:00" in out
        assert "nameservers: ns1.example.com, ns2.example.com" in out
        assert r"registrant name: Example\nPerson" in out
        assert "registrant email: person@example.com" in out
        assert "registrant country: NL" in out
        assert "registrant phone: unavailable" in out
        assert "cloudflare: not configured" in out

    def test_whois_details_are_unavailable(self, no_cf_env, monkeypatch, capsys):
        class _Registry:
            def __init__(self, _http):
                pass

            def lookup(self, domain, *, include_details=False):
                return RegistryInfo(domain=domain, registered=True, source="whois")

        monkeypatch.setattr(cli, "Registry", _Registry)
        assert cli.app(["info", "example.de"]) == 0
        out = capsys.readouterr().out
        assert "registered: unavailable" in out
        assert "nameservers: unavailable" in out
        assert "registrant name: unavailable" in out

    def test_registry_failure_does_not_claim_available(self, no_cf_env, monkeypatch, capsys):
        class _Registry:
            def __init__(self, _http):
                pass

            def lookup(self, domain, *, include_details=False):
                raise RegistryError(domain, "rate limited")

        monkeypatch.setattr(cli, "Registry", _Registry)
        assert cli.app(["info", "example.com"]) == 0
        out = capsys.readouterr().out
        assert "lookup failed (rate limited)" in out
        assert "not registered" not in out

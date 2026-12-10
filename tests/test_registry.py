from datetime import UTC, datetime

import httpx
import pytest

from cf_domain_watcher.registry import Registry, RegistryError

_BOOTSTRAP = {
    "services": [
        [["com", "net"], ["https://rdap.verisign.com/com/v1/"]],
        [["io"], ["https://rdap.identitydigital.services/rdap"]],
    ]
}

_RDAP = {
    "status": ["client transfer prohibited"],
    "events": [
        {"eventAction": "expiration", "eventDate": "2026-12-14T13:39:26Z"},
        {"eventAction": "last changed", "eventDate": "2025-12-15T08:18:13Z"},
    ],
    "entities": [
        {
            "roles": ["registrar"],
            "vcardArray": ["vcard", [["fn", {}, "text", "Example Registrar Inc."]]],
        }
    ],
}

_IANA = {
    "com": "domain:       COM\n\nwhois:        whois.verisign-grs.com\n",
    "de": "domain:       DE\n\nwhois:        whois.denic.de\n",
    "zz": "domain:       ZZ\n\nstatus:       ACTIVE\n",
}

_VERISIGN_FREE = (
    'No match for "FREE.COM".\n>>> Last update of whois database: 2026-12-10T18:05:44Z <<<\n'
)
_VERISIGN_TAKEN = """   Domain Name: EXAMPLE.COM
   Registrar: Example Registrar Inc.
   Updated Date: 2025-12-15T08:18:13Z
   Registry Expiry Date: 2026-12-14T13:39:26Z
   Domain Status: clientTransferProhibited https://icann.org/epp#clientTransferProhibited
   Domain Status: pendingDelete https://icann.org/epp#pendingDelete
"""
_DENIC_FREE = "Domain: free-name.de\nStatus: free\n"
_DENIC_TAKEN = (
    "Domain: example.de\nNserver: a.example.net\nStatus: connect\n"
    "Changed: 2024-03-01T10:00:00+01:00\n"
)
_RATE_LIMITED = "%ERROR:55000000002: access control limit exceeded\n"


def _http(routes):
    seen = []

    def handler(request):
        seen.append(str(request.url))
        status, payload = routes.get(str(request.url), (404, {}))
        return httpx.Response(status, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def _whois(answers):
    calls = []

    def query(server, text):
        calls.append((server, text))
        if server == "whois.iana.org":
            return _IANA[text]
        answer = answers[(server, text)]
        if isinstance(answer, Exception):
            raise answer
        return answer

    return query, calls


_BOOT_URL = "https://data.iana.org/rdap/dns.json"


class TestRdap:
    def test_uses_authoritative_server_from_bootstrap(self):
        http, seen = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/example.com": (200, _RDAP),
            }
        )
        info = Registry(http, whois_query=_whois({})[0]).lookup("example.com")
        assert info.source == "rdap"
        assert info.registered is True
        assert info.status == ["client transfer prohibited"]
        assert info.expires_at == datetime(2026, 12, 14, 13, 39, 26, tzinfo=UTC)
        assert info.last_changed == datetime(2025, 12, 15, 8, 18, 13, tzinfo=UTC)
        assert info.registrar == "Example Registrar Inc."
        assert seen[-1] == "https://rdap.verisign.com/com/v1/domain/example.com"

    def test_base_without_trailing_slash(self):
        http, _seen = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.identitydigital.services/rdap/domain/a.io": (200, _RDAP),
            }
        )
        assert Registry(http, whois_query=_whois({})[0]).lookup("a.io").registered is True

    def test_404_means_not_registered(self):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        info = Registry(http, whois_query=_whois({})[0]).lookup("free.com", include_details=True)
        assert info.registered is False
        assert info.source == "rdap"
        assert info.registrant is None

    def test_bootstrap_fetched_once(self):
        http, seen = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        registry = Registry(http, whois_query=_whois({})[0])
        registry.lookup("a.com")
        registry.lookup("b.com")
        assert seen.count(_BOOT_URL) == 1

    def test_server_error_raises_registry_error(self):
        http, _ = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (503, {}),
            }
        )
        with pytest.raises(RegistryError):
            Registry(http, whois_query=_whois({})[0]).lookup("x.com")

    def test_details_are_extracted_only_when_requested(self):
        payload = {
            **_RDAP,
            "events": [
                *_RDAP["events"],
                {"eventAction": "registration", "eventDate": "2020-01-02T00:00:00Z"},
            ],
            "nameservers": [{"ldhName": "NS1.EXAMPLE.COM"}, {"ldhName": "ns2.example.com"}],
            "entities": [
                *_RDAP["entities"],
                {
                    "roles": ["registrant"],
                    "vcardArray": [
                        "vcard",
                        [
                            ["fn", {}, "text", "Example Person"],
                            ["org", {}, "text", ["Example", "Department"]],
                            ["email", {}, "text", "person@example.com"],
                            ["email", {}, "text", "other@example.com"],
                            ["tel", {}, "uri", "tel:+1-555-0100"],
                            ["adr", {}, "text", ["", "", "", "City", "Region", "123", "Country"]],
                        ],
                    ],
                },
                {"roles": ["registrant"], "vcardArray": ["vcard", [["fn", {}, "text", "Other"]]]},
            ],
        }
        http, seen = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (200, payload),
            }
        )
        registry = Registry(http)
        info = registry.lookup("x.com", include_details=True)
        assert info.registered_at == datetime(2020, 1, 2, tzinfo=UTC)
        assert info.nameservers == ["NS1.EXAMPLE.COM", "ns2.example.com"]
        assert info.registrant is not None
        assert info.registrant.model_dump() == {
            "name": "Example Person",
            "organization": "Example, Department",
            "email": "person@example.com",
            "phone": "tel:+1-555-0100",
            "city": "City",
            "region": "Region",
            "postal_code": "123",
            "country": "Country",
        }
        assert len(seen) == 2
        ordinary = registry.lookup("x.com")
        assert ordinary.registrant is None
        assert ordinary.nameservers == []
        assert ordinary.registered_at is None

    def test_missing_and_redacted_details(self):
        payload = {
            "entities": [
                {
                    "roles": ["registrant"],
                    "vcardArray": ["vcard", [["fn", {}, "text", "REDACTED"]]],
                },
                {
                    "roles": ["registrant"],
                    "vcardArray": ["vcard", [["email", {}, "text", "other@example.com"]]],
                },
            ]
        }
        http, _ = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (200, payload),
            }
        )
        info = Registry(http).lookup("x.com", include_details=True)
        assert info.registrant is not None
        assert info.registrant.name == "REDACTED"
        assert info.registrant.email is None
        assert info.registered_at is None
        assert info.nameservers == []

    @pytest.mark.parametrize(
        "payload",
        [
            {"entities": [{"roles": ["registrant"], "vcardArray": ["vcard", None]}]},
            {"entities": [{"roles": ["registrant"], "vcardArray": ["vcard", [["fn"]]]}]},
            {
                "entities": [
                    {"roles": ["registrant"], "vcardArray": ["vcard", [["adr", {}, "text", "bad"]]]}
                ]
            },
            {"nameservers": "bad"},
            {"nameservers": [{"ldhName": 123}]},
        ],
        ids=["card-properties", "short-property", "bad-address", "nameservers", "nameserver-name"],
    )
    def test_malformed_details_raise_registry_error(self, payload):
        http, _ = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (200, payload),
            }
        )
        with pytest.raises(RegistryError, match="RDAP lookup failed"):
            Registry(http).lookup("x.com", include_details=True)

    def test_rate_limit_is_not_available(self):
        http, _ = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (429, {}),
            }
        )
        with pytest.raises(RegistryError):
            Registry(http).lookup("x.com", include_details=True)


class TestMalformedRdap:
    @pytest.mark.parametrize(
        "payload",
        [{"events": "oops"}, {"entities": [1]}, {"status": "active"}, []],
        ids=["events-string", "entity-int", "status-string", "not-an-object"],
    )
    def test_bad_domain_payload_raises_registry_error(self, payload):
        http, _ = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (200, payload),
            }
        )
        with pytest.raises(RegistryError):
            Registry(http, whois_query=_whois({})[0]).lookup("x.com")

    @pytest.mark.parametrize("payload", [{}, {"services": "no"}, {"services": [["com"]]}])
    def test_bad_bootstrap_raises_registry_error(self, payload):
        http, _ = _http({_BOOT_URL: (200, payload)})
        with pytest.raises(RegistryError):
            Registry(http, whois_query=_whois({})[0]).lookup("x.com")

    def test_null_status_and_bad_date_are_tolerated(self):
        payload = {
            "status": None,
            "events": [{"eventAction": "expiration", "eventDate": "soon"}],
        }
        http, _ = _http(
            {
                _BOOT_URL: (200, _BOOTSTRAP),
                "https://rdap.verisign.com/com/v1/domain/x.com": (200, payload),
            }
        )
        info = Registry(http, whois_query=_whois({})[0]).lookup("x.com")
        assert info.status == []
        assert info.expires_at is None


class TestAwareDates:
    def test_naive_whois_date_is_utc(self):
        answer = "Domain Name: X.DE\nRegistry Expiry Date: 2026-12-14T13:39:26\n"
        query = _whois({("whois.denic.de", "x.de"): answer})[0]
        info = Registry(_http({})[0], whois_query=query).whois_lookup("x.de")
        assert info.expires_at == datetime(2026, 12, 14, 13, 39, 26, tzinfo=UTC)


class TestWhoisFallback:
    @pytest.mark.parametrize(
        ("domain", "answer", "registered", "status"),
        [
            ("free-name.de", _DENIC_FREE, False, []),
            ("example.de", _DENIC_TAKEN, True, ["connect"]),
        ],
        ids=["denic-free", "denic-taken"],
    )
    def test_tld_without_rdap_uses_whois(self, domain, answer, registered, status):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        query, calls = _whois({("whois.denic.de", domain): answer})
        info = Registry(http, whois_query=query).lookup(domain, include_details=True)
        assert info.source == "whois"
        assert info.registered is registered
        assert info.status == status
        assert info.registrant is None
        assert info.nameservers == []
        assert info.registered_at is None
        assert ("whois.iana.org", "de") in calls

    def test_rate_limit_text_is_an_error_not_free(self):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        query, _ = _whois({("whois.denic.de", "example.de"): _RATE_LIMITED})
        with pytest.raises(RegistryError):
            Registry(http, whois_query=query).lookup("example.de")

    def test_tld_without_any_server_raises(self):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        with pytest.raises(RegistryError):
            Registry(http, whois_query=_whois({})[0]).lookup("a.zz")

    def test_socket_failure_raises_registry_error(self):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        query, _ = _whois({("whois.denic.de", "example.de"): OSError("timed out")})
        with pytest.raises(RegistryError):
            Registry(http, whois_query=query).lookup("example.de")


class TestConfirmUnregistered:
    @pytest.mark.parametrize(
        ("answer", "expected"),
        [(_VERISIGN_FREE, True), (_VERISIGN_TAKEN, False), (OSError("down"), None)],
        ids=["confirmed", "contradicted", "unavailable"],
    )
    def test_confirms_via_whois(self, answer, expected):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        query, _ = _whois({("whois.verisign-grs.com", "free.com"): answer})
        assert Registry(http, whois_query=query).confirm_unregistered("free.com") is expected

    def test_whois_parses_epp_statuses_and_dates(self):
        http, _ = _http({_BOOT_URL: (200, _BOOTSTRAP)})
        query, _ = _whois({("whois.verisign-grs.com", "free.com"): _VERISIGN_TAKEN})
        registry = Registry(http, whois_query=query)
        info = registry.whois_lookup("free.com")
        assert info.status == ["client transfer prohibited", "pending delete"]
        assert info.expires_at == datetime(2026, 12, 14, 13, 39, 26, tzinfo=UTC)
        assert info.last_changed == datetime(2025, 12, 15, 8, 18, 13, tzinfo=UTC)
        assert info.registrar == "Example Registrar Inc."

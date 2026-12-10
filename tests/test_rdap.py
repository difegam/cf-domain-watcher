from datetime import UTC, datetime

import httpx
import pytest

from cf_domain_register.rdap import fetch_rdap

_RDAP = {
    "ldhName": "BIKEFITTING.COM",
    "status": ["client transfer prohibited"],
    "events": [
        {"eventAction": "registration", "eventDate": "1999-12-14T13:39:31Z"},
        {"eventAction": "expiration", "eventDate": "2026-12-14T13:39:26Z"},
    ],
    "entities": [
        {
            "roles": ["registrar"],
            "vcardArray": [
                "vcard",
                [["version", {}, "text", "4.0"], ["fn", {}, "text", "Key-Systems GmbH"]],
            ],
        }
    ],
}


def _client(status_code, payload=None):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status_code, json=payload)

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


class TestFetchRdap:
    def test_parses_status_expiry_and_registrar(self):
        http, seen = _client(200, _RDAP)
        info = fetch_rdap("bikefitting.com", http)
        assert str(seen[0].url) == "https://rdap.org/domain/bikefitting.com"
        assert info.domain == "bikefitting.com"
        assert info.status == ["client transfer prohibited"]
        assert info.expires_at == datetime(2026, 12, 14, 13, 39, 26, tzinfo=UTC)
        assert info.registrar == "Key-Systems GmbH"

    def test_404_returns_none(self):
        http, _ = _client(404, {"errorCode": 404})
        assert fetch_rdap("gone.com", http) is None

    def test_server_error_raises(self):
        http, _ = _client(503, {})
        with pytest.raises(httpx.HTTPError):
            fetch_rdap("bikefitting.com", http)

    def test_naive_expiry_is_utc_and_null_status_is_empty(self):
        payload = {
            "status": None,
            "events": [{"eventAction": "expiration", "eventDate": "2026-12-14T13:39:26"}],
        }
        http, _ = _client(200, payload)
        info = fetch_rdap("bikefitting.com", http)
        assert info.status == []
        assert info.expires_at == datetime(2026, 12, 14, 13, 39, 26, tzinfo=UTC)

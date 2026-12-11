"""Property tests: untrusted text must never crash the parsers with an unexpected exception."""

import contextlib
import json

import httpx
from hypothesis import given, settings
from hypothesis import strategies as st
from pydantic import TypeAdapter, ValidationError

from cf_domain_watcher.fields import DomainName, normalize_domain
from cf_domain_watcher.registry import Registry, RegistryError, RegistryInfo, _parse_whois

_DOMAIN = TypeAdapter(DomainName)
_LDH = set("abcdefghijklmnopqrstuvwxyz0123456789-.")


@given(st.text())
def test_domain_normaliser_only_raises_value_error(raw):
    try:
        name = normalize_domain(raw)
    except ValueError:
        return
    assert set(name) <= _LDH
    assert "\r" not in name
    assert "\n" not in name
    assert len(name) <= 253
    assert normalize_domain(name) == name


@given(st.text())
def test_domain_type_rejects_with_validation_error_only(raw):
    with contextlib.suppress(ValidationError):
        _DOMAIN.validate_python(raw)


@given(st.text())
def test_whois_parser_returns_info_or_registry_error(text):
    try:
        info = _parse_whois("example.de", text)
    except RegistryError:
        return
    assert isinstance(info, RegistryInfo)


_JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=20),
    lambda children: (
        st.lists(children, max_size=4)
        | st.dictionaries(
            st.sampled_from(
                [
                    "status",
                    "events",
                    "entities",
                    "roles",
                    "vcardArray",
                    "eventAction",
                    "eventDate",
                    "services",
                    "nameservers",
                    "ldhName",
                ]
            ),
            children,
            max_size=4,
        )
    ),
    max_leaves=15,
)


@settings(max_examples=200)
@given(_JSON)
def test_rdap_response_gives_info_or_registry_error(payload):
    def handler(request):
        if "dns.json" in str(request.url):
            return httpx.Response(200, json={"services": [[["com"], ["https://rdap.test/"]]]})
        return httpx.Response(200, content=json.dumps(payload).encode())

    registry = Registry(httpx.Client(transport=httpx.MockTransport(handler)))
    for include_details in (False, True):
        try:
            info = registry.lookup("example.com", include_details=include_details)
        except RegistryError:
            continue
        assert info.registered is True

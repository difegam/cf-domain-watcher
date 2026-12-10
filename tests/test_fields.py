import pytest
from pydantic import TypeAdapter, ValidationError

from cf_domain_watcher.fields import DomainName

_DOMAIN = TypeAdapter(DomainName)


class TestDomainName:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [
            (" Example.COM. ", "example.com"),
            ("Bücher.de", "xn--bcher-kva.de"),
            ("a-b.co.uk", "a-b.co.uk"),
            ("xn--bcher-kva.de", "xn--bcher-kva.de"),
        ],
        ids=["messy", "idn", "hyphen", "punycode"],
    )
    def test_normalises(self, raw, expected):
        assert _DOMAIN.validate_python(raw) == expected

    @pytest.mark.parametrize(
        "raw",
        [
            "a.com\r\nevil",
            "foo bar.com",
            "a_b.com",
            "-a.com",
            "a-.com",
            "a..com",
            "localhost",
            "a.com/path",
            ("a" * 64) + ".com",
            ".".join(["a" * 60] * 5) + ".com",
            "",
        ],
        ids=[
            "crlf",
            "space",
            "underscore",
            "leading-hyphen",
            "trailing-hyphen",
            "empty-label",
            "single-label",
            "path",
            "long-label",
            "long-name",
            "empty",
        ],
    )
    def test_rejects(self, raw):
        with pytest.raises(ValidationError):
            _DOMAIN.validate_python(raw)

import httpx
import pytest
from pydantic import HttpUrl, TypeAdapter

from cf_domain_watcher.monitor import HealthMonitor

_HC = TypeAdapter(HttpUrl).validate_python("https://hc-ping.com/abc-123")
_KUMA = TypeAdapter(HttpUrl).validate_python("https://kuma.example.org/api/push/Tok3n?status=up")


def _client(seen, status=200):
    def handler(request):
        seen.append(request)
        return httpx.Response(status)

    return httpx.Client(transport=httpx.MockTransport(handler))


class TestHealthchecks:
    def test_success_posts_to_the_base_url(self):
        seen = []
        HealthMonitor(_HC, _client(seen)).success("2 domains ok")
        assert [(r.method, str(r.url)) for r in seen] == [("POST", "https://hc-ping.com/abc-123")]
        assert seen[0].content == b"2 domains ok"

    def test_failure_posts_to_fail(self):
        seen = []
        HealthMonitor(_HC, _client(seen)).failure("lookup failed")
        assert str(seen[0].url) == "https://hc-ping.com/abc-123/fail"
        assert seen[0].content == b"lookup failed"


class TestUptimeKuma:
    def test_success_is_status_up(self):
        seen = []
        HealthMonitor(_KUMA, _client(seen)).success("OK")
        assert seen[0].method == "GET"
        assert seen[0].url.params["status"] == "up"
        assert seen[0].url.params["msg"] == "OK"
        assert seen[0].url.path == "/api/push/Tok3n"

    def test_failure_is_status_down(self):
        seen = []
        HealthMonitor(_KUMA, _client(seen)).failure("boom")
        assert seen[0].url.params["status"] == "down"
        assert seen[0].url.params["msg"] == "boom"


class TestNeverRaises:
    @pytest.mark.parametrize("method", ["success", "failure"])
    def test_http_error_is_logged_not_raised(self, method, caplog):
        def handler(request):
            raise httpx.ConnectError("down", request=request)

        client = httpx.Client(transport=httpx.MockTransport(handler))
        getattr(HealthMonitor(_HC, client), method)("x")
        assert "health monitor ping failed" in caplog.text

    def test_error_status_is_logged_not_raised(self, caplog):
        HealthMonitor(_HC, _client([], status=500)).success("x")
        assert "health monitor ping failed" in caplog.text

    def test_log_does_not_leak_the_url(self, caplog):
        HealthMonitor(_HC, _client([], status=500)).success("x")
        assert "abc-123" not in caplog.text

import json
import smtplib

import httpx
import pytest

from cf_domain_watcher.notify import Notifier


class _FakeSMTP:
    sent = []
    fail = False

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port

    def __enter__(self):
        if _FakeSMTP.fail:
            raise OSError("smtp down")
        return self

    def __exit__(self, *_exc):
        return False

    def starttls(self):
        pass

    def login(self, user, password):
        pass

    def send_message(self, message):
        _FakeSMTP.sent.append(message)


def _recorder(status=200):
    seen = []

    def handler(request):
        seen.append(request)
        return httpx.Response(status, json={"id": "email-id"})

    return httpx.Client(transport=httpx.MockTransport(handler)), seen


class TestWebhook:
    def test_ntfy_gets_plain_text_and_title(self, settings_factory):
        http, seen = _recorder()
        settings = settings_factory(notify_url="https://ntfy.sh/topic")
        Notifier(settings, http).send("example.com: bought", "for 9.77 USD")
        assert str(seen[0].url) == "https://ntfy.sh/topic"
        assert seen[0].content.decode() == "example.com: bought\nfor 9.77 USD"
        assert seen[0].headers["Title"] == "example.com: bought"
        assert "Priority" not in seen[0].headers

    def test_urgent_sets_ntfy_priority(self, settings_factory):
        http, seen = _recorder()
        Notifier(settings_factory(notify_url="https://ntfy.sh/t"), http).send("s", "b", urgent=True)
        assert seen[0].headers["Priority"] == "urgent"

    @pytest.mark.parametrize(
        ("url", "key"),
        [
            ("https://hooks.slack.com/services/T/B/x", "text"),
            ("https://discord.com/api/webhooks/1/x", "content"),
            ("https://discordapp.com/api/webhooks/1/x", "content"),
        ],
        ids=["slack", "discord", "discordapp"],
    )
    def test_chat_webhooks_get_json(self, settings_factory, url, key):
        http, seen = _recorder()
        Notifier(settings_factory(notify_url=url), http).send("subj", "body")
        assert json.loads(seen[0].content) == {key: "subj\nbody"}


class TestResend:
    def test_posts_email_to_resend(self, settings_factory):
        http, seen = _recorder()
        settings = settings_factory(
            resend_api_key="re_123", email_from="Watcher <w@x.io>", email_to="a@x.io,b@x.io"
        )
        Notifier(settings, http).send("DROPPED: example.com", "go", urgent=True)
        request = seen[0]
        assert str(request.url) == "https://api.resend.com/emails"
        assert request.headers["Authorization"] == "Bearer re_123"
        assert request.headers["User-Agent"].startswith("cf-domain-watcher")
        assert json.loads(request.content) == {
            "from": "Watcher <w@x.io>",
            "to": ["a@x.io", "b@x.io"],
            "subject": "[URGENT] DROPPED: example.com",
            "text": "go",
        }

    def test_resend_failure_does_not_raise(self, settings_factory):
        http, _ = _recorder(status=403)
        settings = settings_factory(resend_api_key="re_1", email_from="w@x.io", email_to="a@x.io")
        Notifier(settings, http).send("subj", "body")

    def test_resend_needs_from_and_to(self, settings_factory):
        http, seen = _recorder()
        Notifier(settings_factory(resend_api_key="re_1"), http).send("subj", "body")
        assert seen == []


class TestSmtp:
    def test_sends_email(self, settings_factory, monkeypatch):
        monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
        _FakeSMTP.sent, _FakeSMTP.fail = [], False
        settings = settings_factory(smtp_host="mail", email_from="a@x.io", email_to="b@x.io")
        Notifier(settings, _recorder()[0]).send("subj", "body")
        assert len(_FakeSMTP.sent) == 1
        assert _FakeSMTP.sent[0]["Subject"] == "subj"
        assert _FakeSMTP.sent[0]["To"] == "b@x.io"

    def test_send_never_raises(self, settings_factory, monkeypatch):
        monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
        _FakeSMTP.fail = True

        def handler(request):
            raise httpx.ConnectError("down", request=request)

        settings = settings_factory(
            notify_url="https://ntfy.sh/topic", smtp_host="mail", email_to="b@x.io"
        )
        http = httpx.Client(transport=httpx.MockTransport(handler))
        Notifier(settings, http).send("subj", "body")

    def test_no_channels_makes_no_request(self, settings_factory):
        http, seen = _recorder()
        Notifier(settings_factory(), http).send("subj", "body")
        assert seen == []

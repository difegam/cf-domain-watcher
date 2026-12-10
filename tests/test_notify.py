import smtplib

import httpx

from cf_domain_register.notify import Notifier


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


def _http(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


class TestNotifier:
    def test_webhook_posts_subject_and_body(self, settings_factory):
        seen = []

        def handler(request):
            seen.append(request)
            return httpx.Response(200)

        settings = settings_factory(notify_url="https://ntfy.sh/topic")
        Notifier(settings, _http(handler)).send("bikefitting.com: bought", "for 9.77 USD")
        assert str(seen[0].url) == "https://ntfy.sh/topic"
        assert "bikefitting.com: bought" in seen[0].content.decode()
        assert "for 9.77 USD" in seen[0].content.decode()

    def test_smtp_sends_email(self, settings_factory, monkeypatch):
        monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
        _FakeSMTP.sent, _FakeSMTP.fail = [], False
        settings = settings_factory(smtp_host="mail", smtp_from="a@x.io", smtp_to="b@x.io")
        Notifier(settings, _http(lambda r: httpx.Response(200))).send("subj", "body")
        assert len(_FakeSMTP.sent) == 1
        assert _FakeSMTP.sent[0]["Subject"] == "subj"
        assert _FakeSMTP.sent[0]["To"] == "b@x.io"

    def test_send_never_raises(self, settings_factory, monkeypatch):
        monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
        _FakeSMTP.fail = True

        def handler(request):
            raise httpx.ConnectError("down", request=request)

        settings = settings_factory(
            notify_url="https://ntfy.sh/topic", smtp_host="mail", smtp_to="b@x.io"
        )
        Notifier(settings, _http(handler)).send("subj", "body")

    def test_no_channels_makes_no_request(self, settings_factory):
        seen = []
        Notifier(settings_factory(), _http(lambda r: seen.append(r))).send("subj", "body")
        assert seen == []

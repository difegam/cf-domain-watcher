"""Send alerts to the log, an optional webhook, Resend and SMTP email.

Exports ``Notifier``. A failing channel is logged and never interrupts the watcher.
"""

import logging
import smtplib
from email.message import EmailMessage
from typing import TYPE_CHECKING, Final
from urllib.parse import urlsplit

import httpx

if TYPE_CHECKING:
    from cf_domain_watcher.config import Settings

__all__: list[str] = ["Notifier"]

_RESEND_URL: Final = "https://api.resend.com/emails"
_USER_AGENT: Final = "cf-domain-watcher/0.1"
_SMTP_TIMEOUT_SECONDS: Final = 30.0
_URGENT_PREFIX: Final = "[URGENT] "
_SLACK_HOSTS: Final = frozenset({"hooks.slack.com"})
_DISCORD_HOSTS: Final = frozenset({"discord.com", "discordapp.com"})

logger = logging.getLogger(__name__)


class Notifier:
    """Fan a message out to every configured channel."""

    def __init__(self, settings: Settings, http: httpx.Client) -> None:
        self._settings = settings
        self._http = http

    def send(self, subject: str, body: str, *, urgent: bool = False) -> None:
        """Log the message and deliver it to every configured channel."""
        logger.warning("%s: %s", subject, body)
        s = self._settings
        if s.notify_url:
            self._post_webhook(s.notify_url, subject, body, urgent=urgent)
        email_subject = f"{_URGENT_PREFIX}{subject}" if urgent else subject
        if s.resend_api_key and s.email_from and s.email_recipients():
            self._send_resend(email_subject, body)
        if s.smtp_host and s.email_recipients():
            self._send_smtp(email_subject, body)

    def _post_webhook(self, url: str, subject: str, body: str, *, urgent: bool) -> None:
        text = f"{subject}\n{body}"
        host = urlsplit(url).hostname or ""
        try:
            if host in _SLACK_HOSTS:
                response = self._http.post(url, json={"text": text})
            elif host in _DISCORD_HOSTS:
                response = self._http.post(url, json={"content": text})
            else:
                headers = {"Title": subject, **({"Priority": "urgent"} if urgent else {})}
                response = self._http.post(url, content=text.encode(), headers=headers)
            response.raise_for_status()
        except httpx.HTTPError, UnicodeEncodeError:
            logger.exception("webhook notification failed")

    def _send_resend(self, subject: str, body: str) -> None:
        s = self._settings
        if s.resend_api_key is None:
            return
        try:
            response = self._http.post(
                _RESEND_URL,
                json={
                    "from": s.email_from,
                    "to": s.email_recipients(),
                    "subject": subject,
                    "text": body,
                },
                headers={
                    "Authorization": f"Bearer {s.resend_api_key.get_secret_value()}",
                    "User-Agent": _USER_AGENT,
                },
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logger.exception("Resend email notification failed")

    def _send_smtp(self, subject: str, body: str) -> None:
        s = self._settings
        if s.smtp_host is None:
            return
        recipients = s.email_recipients()
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = s.email_from or s.smtp_user or recipients[0]
        message["To"] = ", ".join(recipients)
        message.set_content(body)
        try:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=_SMTP_TIMEOUT_SECONDS) as smtp:
                smtp.starttls()
                if s.smtp_user and s.smtp_password:
                    smtp.login(s.smtp_user, s.smtp_password.get_secret_value())
                smtp.send_message(message)
        except OSError, smtplib.SMTPException:
            logger.exception("email notification failed")

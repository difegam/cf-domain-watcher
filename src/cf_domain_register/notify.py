"""Send alerts to the log, an optional webhook and optional SMTP email.

Exports ``Notifier``. A failing channel is logged and never interrupts the watcher.
"""

import logging
import smtplib
from email.message import EmailMessage
from typing import TYPE_CHECKING, Final

import httpx

if TYPE_CHECKING:
    from cf_domain_register.config import Settings

__all__: list[str] = ["Notifier"]

_SMTP_TIMEOUT_SECONDS: Final = 30.0

logger = logging.getLogger(__name__)


class Notifier:
    """Fan a message out to every configured channel."""

    def __init__(self, settings: Settings, http: httpx.Client) -> None:
        self._settings = settings
        self._http = http

    def send(self, subject: str, body: str) -> None:
        """Log the message and deliver it to the webhook and email, if configured."""
        logger.warning("%s: %s", subject, body)
        if self._settings.notify_url:
            self._post_webhook(subject, body)
        if self._settings.smtp_host and self._settings.smtp_to:
            self._send_email(subject, body)

    def _post_webhook(self, subject: str, body: str) -> None:
        try:
            response = self._http.post(
                self._settings.notify_url,
                content=f"{subject}\n{body}".encode(),
                headers={"Title": subject},
            )
            response.raise_for_status()
        except httpx.HTTPError:
            logger.exception("webhook notification failed")

    def _send_email(self, subject: str, body: str) -> None:
        s = self._settings
        message = EmailMessage()
        message["Subject"] = subject
        message["From"] = s.smtp_from or s.smtp_user or s.smtp_to
        message["To"] = s.smtp_to
        message.set_content(body)
        try:
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=_SMTP_TIMEOUT_SECONDS) as smtp:
                smtp.starttls()
                if s.smtp_user and s.smtp_password:
                    smtp.login(s.smtp_user, s.smtp_password.get_secret_value())
                smtp.send_message(message)
        except OSError, smtplib.SMTPException:
            logger.exception("email notification failed")

"""Ping an external dead-man's-switch so you hear when the watcher itself stops.

Exports ``HealthMonitor``. Works with Healthchecks.io style URLs (``POST <url>`` for success and
``POST <url>/fail`` for failure) and with Uptime Kuma push URLs (``GET <url>?status=up|down``).
"""

import logging
from typing import TYPE_CHECKING, Final

import httpx

if TYPE_CHECKING:
    from pydantic import HttpUrl

__all__: list[str] = ["HealthMonitor"]

_PING_TIMEOUT_SECONDS: Final = 10.0
_MAX_MESSAGE_LENGTH: Final = 1000
_UPTIME_KUMA_PATH: Final = "/api/push/"

logger = logging.getLogger(__name__)


class HealthMonitor:
    """Report each check as up or down to one monitoring URL; a failing ping is only logged."""

    def __init__(self, url: HttpUrl, http: httpx.Client) -> None:
        self._http = http
        self._kuma = _UPTIME_KUMA_PATH in (url.path or "")
        # Uptime Kuma's own query string (status=up&msg=OK&ping=) is rebuilt per ping.
        self._base = str(url).split("?", 1)[0].rstrip("/")

    def success(self, message: str = "OK") -> None:
        """Tell the monitor the last check went fine."""
        self._ping(up=True, message=message)

    def failure(self, message: str) -> None:
        """Tell the monitor the last check hit an error."""
        self._ping(up=False, message=message)

    def _ping(self, *, up: bool, message: str) -> None:
        text = message[:_MAX_MESSAGE_LENGTH]
        try:
            if self._kuma:
                response = self._http.get(
                    self._base,
                    params={"status": "up" if up else "down", "msg": text, "ping": ""},
                    timeout=_PING_TIMEOUT_SECONDS,
                )
            else:
                response = self._http.post(
                    self._base if up else f"{self._base}/fail",
                    content=text.encode(),
                    timeout=_PING_TIMEOUT_SECONDS,
                )
            response.raise_for_status()
        except httpx.HTTPError as e:
            # The URL carries the monitor's secret, so log only the error type and status.
            logger.warning("health monitor ping failed: %s", type(e).__name__)

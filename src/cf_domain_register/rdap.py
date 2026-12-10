"""Look up a domain's registry status over RDAP.

Exports ``RdapInfo`` and ``fetch_rdap``. ``rdap.org`` redirects to the authoritative RDAP server
for any TLD, so the lookup works for every domain.
"""

from datetime import UTC, datetime
from typing import Final

import httpx
from pydantic import BaseModel, ConfigDict, Field

__all__: list[str] = ["RdapInfo", "fetch_rdap"]

_RDAP_URL: Final = "https://rdap.org/domain/{domain}"


class RdapInfo(BaseModel):
    """What the registry says about a domain right now."""

    model_config = ConfigDict(frozen=True)

    domain: str = Field(description="The domain looked up.")
    status: list[str] = Field(description="EPP statuses, e.g. 'pending delete'.")
    expires_at: datetime | None = Field(default=None, description="Registry expiry date.")
    registrar: str | None = Field(default=None, description="Sponsoring registrar name.")


def fetch_rdap(domain: str, http: httpx.Client) -> RdapInfo | None:
    """Fetch RDAP data for ``domain``.

    Returns:
        The parsed record, or ``None`` when the registry no longer knows the domain (HTTP 404).

    Raises:
        httpx.HTTPError: On network failures or any other non-success response.
    """
    response = http.get(_RDAP_URL.format(domain=domain), follow_redirects=True)
    if response.status_code == httpx.codes.NOT_FOUND:
        return None
    response.raise_for_status()
    data = response.json()
    return RdapInfo(
        domain=domain,
        status=data.get("status") or [],
        expires_at=_expiry(data),
        registrar=_registrar(data),
    )


def _expiry(data: dict) -> datetime | None:
    for event in data.get("events", []):
        if event.get("eventAction") == "expiration":
            expires = datetime.fromisoformat(event["eventDate"])
            return expires if expires.tzinfo else expires.replace(tzinfo=UTC)
    return None


def _registrar(data: dict) -> str | None:
    for entity in data.get("entities", []):
        if "registrar" in entity.get("roles", []):
            vcard = entity.get("vcardArray", [None, []])[1]
            return next((item[3] for item in vcard if item[0] == "fn"), None)
    return None

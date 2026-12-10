"""Look up a domain's registry status over RDAP, falling back to WHOIS.

Exports ``Registry``, ``RegistryInfo`` and ``RegistryError``. The RDAP server for each TLD comes
from the IANA bootstrap file; TLDs without RDAP are queried over WHOIS (port 43), with the server
found through ``whois.iana.org``.
"""

import re
import socket
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Annotated, Any, Final, Literal

import httpx
from pydantic import AwareDatetime, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError

__all__: list[str] = [
    "RegistrantContact",
    "Registry",
    "RegistryError",
    "RegistryInfo",
    "socket_whois",
]

_BOOTSTRAP_URL: Final = "https://data.iana.org/rdap/dns.json"
_BOOTSTRAP_TTL_SECONDS: Final = 86400.0
_IANA_WHOIS: Final = "whois.iana.org"
_WHOIS_PORT: Final = 43
_WHOIS_TIMEOUT_SECONDS: Final = 15.0

_FREE_MARKERS: Final = (
    "no match for",
    "status: free",
    "not found",
    "no data found",
    "no entries found",
    "domain not found",
)
_REGISTERED_PREFIXES: Final = ("domain name:", "domain:", "domain status:", "status:")
_STATUS_PREFIXES: Final = ("domain status:", "status:")
_EXPIRY_PREFIXES: Final = (
    "registry expiry date:",
    "registrar registration expiration date:",
    "expiration date:",
    "expiry date:",
    "paid-till:",
)
_CHANGED_PREFIXES: Final = ("updated date:", "changed:", "last-update:")

type WhoisQuery = Callable[[str, str], str]


class RegistryError(Exception):
    """The registry could not be queried or its answer could not be understood."""

    def __init__(self, domain: str, reason: str) -> None:
        self.domain = domain
        self.reason = reason
        super().__init__(f"{domain}: {reason}")


class RegistrantContact(BaseModel):
    """Publicly available registrant contact details."""

    model_config = ConfigDict(frozen=True)

    name: str | None = Field(default=None, description="Registrant name.")
    organization: str | None = Field(default=None, description="Registrant organisation.")
    email: str | None = Field(default=None, description="Registrant email.")
    phone: str | None = Field(default=None, description="Registrant telephone.")
    city: str | None = Field(default=None, description="Registrant city.")
    region: str | None = Field(default=None, description="Registrant region.")
    postal_code: str | None = Field(default=None, description="Registrant postal code.")
    country: str | None = Field(default=None, description="Registrant country.")


class RegistryInfo(BaseModel):
    """What the registry says about a domain right now."""

    model_config = ConfigDict(frozen=True)

    domain: str = Field(description="The domain looked up.")
    registered: bool = Field(description="False when the registry has no record of it.")
    status: list[str] = Field(default_factory=list, description="Statuses, e.g. 'pending delete'.")
    expires_at: AwareDatetime | None = Field(default=None, description="Registry expiry date.")
    last_changed: AwareDatetime | None = Field(default=None, description="Last registry update.")
    registrar: str | None = Field(default=None, description="Sponsoring registrar name.")
    registered_at: AwareDatetime | None = Field(default=None, description="Registration date.")
    nameservers: list[str] = Field(default_factory=list, description="Registry nameserver names.")
    registrant: RegistrantContact | None = Field(default=None, description="Registrant contact.")
    source: Literal["rdap", "whois"] = Field(description="Protocol that answered.")


def _lenient_date(value: object) -> datetime | None:
    return _parse_date(value) if isinstance(value, str) else None


class _RdapEvent(BaseModel):
    action: str = Field(alias="eventAction")
    date: Annotated[datetime | None, BeforeValidator(_lenient_date)] = Field(
        default=None, alias="eventDate"
    )


class _RdapEntity(BaseModel):
    roles: list[str] = Field(default_factory=list)
    vcard_array: list[Any] = Field(default_factory=lambda: [None, []], alias="vcardArray")

    def full_name(self) -> str | None:
        """Return the vCard ``fn`` value, if there is one."""
        properties = self.vcard_array[1] if len(self.vcard_array) > 1 else []
        if not isinstance(properties, list):
            return None
        return next(
            (p[3] for p in properties if isinstance(p, list) and len(p) > 3 and p[0] == "fn"),
            None,
        )


class _RdapDomain(BaseModel):
    status: list[str] | None = None
    events: list[_RdapEvent] = Field(default_factory=list)
    entities: list[_RdapEntity] = Field(default_factory=list)
    nameservers: object = None

    def event_date(self, action: str) -> datetime | None:
        """Return the date of the first event named ``action``."""
        return next((e.date for e in self.events if e.action == action), None)

    def registrar(self) -> str | None:
        """Return the name of the entity holding the registrar role."""
        return next((e.full_name() for e in self.entities if "registrar" in e.roles), None)

    def registrant(self) -> RegistrantContact | None:
        """Return the first registrant entity with contact details."""
        values: dict[str, str] = {}
        names = {"fn": "name", "org": "organization", "email": "email", "tel": "phone"}
        for entity in self.entities:
            if "registrant" not in entity.roles:
                continue
            for prop in _vcard_properties(entity.vcard_array):
                if prop[0] in names:
                    value = _contact_text(prop[3])
                    if value:
                        values.setdefault(names[prop[0]], value)
                elif prop[0] == "adr":
                    _add_address(values, prop[3])
            if values:
                return RegistrantContact(**values)
        return None

    def nameserver_names(self) -> list[str]:
        """Return the supplied LDH names for the domain's nameservers."""
        if self.nameservers is None:
            return []
        if not isinstance(self.nameservers, list):
            raise ValueError("invalid RDAP nameservers")
        names: list[str] = []
        for server in self.nameservers:
            if not isinstance(server, dict):
                raise ValueError("invalid RDAP nameserver")
            name = server.get("ldhName")
            if name is not None:
                if not isinstance(name, str):
                    raise ValueError("invalid RDAP nameserver name")
                if name:
                    names.append(name)
        return names


def _vcard_properties(vcard: list[Any]) -> list[list[Any]]:
    if not vcard:
        return []
    if len(vcard) < 2 or not isinstance(vcard[1], list):
        raise ValueError("invalid RDAP vCard")
    properties = vcard[1]
    if any(
        not isinstance(prop, list) or len(prop) < 4 or not isinstance(prop[0], str)
        for prop in properties
    ):
        raise ValueError("invalid RDAP vCard property")
    return properties


def _contact_text(value: object) -> str | None:
    if isinstance(value, str):
        return value or None
    if isinstance(value, list) and all(isinstance(part, str) for part in value):
        return ", ".join(part for part in value if part) or None
    if value is None:
        return None
    raise ValueError("invalid RDAP vCard value")


def _add_address(values: dict[str, str], address: object) -> None:
    if not isinstance(address, list):
        raise ValueError("invalid RDAP vCard address")
    for index, field in enumerate(("city", "region", "postal_code", "country"), start=3):
        if index < len(address):
            value = _contact_text(address[index])
            if value:
                values.setdefault(field, value)


class _RdapBootstrap(BaseModel):
    services: list[tuple[list[str], list[str]]]


def socket_whois(server: str, query: str) -> str:
    """Send one WHOIS query to ``server`` on port 43 and return the full answer."""
    with socket.create_connection((server, _WHOIS_PORT), timeout=_WHOIS_TIMEOUT_SECONDS) as conn:
        conn.sendall(f"{query}\r\n".encode())
        chunks: list[bytes] = []
        while chunk := conn.recv(4096):
            chunks.append(chunk)
    return b"".join(chunks).decode("utf-8", errors="replace")


class Registry:
    """Answer "is this domain registered, and in what state?" for any TLD."""

    def __init__(
        self,
        http: httpx.Client,
        *,
        whois_query: WhoisQuery = socket_whois,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._http = http
        self._whois_query = whois_query
        self._clock = clock
        self._rdap_bases: dict[str, str] = {}
        self._bootstrap_loaded_at: float | None = None
        self._whois_servers: dict[str, str | None] = {}

    def lookup(self, domain: str, *, include_details: bool = False) -> RegistryInfo:
        """Look the domain up over RDAP when its TLD has a server, otherwise over WHOIS.

        Set ``include_details`` to extract additional RDAP information for display.

        Raises:
            RegistryError: When no protocol gives a usable answer.
        """
        base = self._rdap_base(domain)
        if base is None:
            return self.whois_lookup(domain)
        return self._rdap_lookup(domain, base, include_details=include_details)

    def whois_lookup(self, domain: str) -> RegistryInfo:
        """Look the domain up over WHOIS.

        Raises:
            RegistryError: When there is no WHOIS server or the answer is not understood.
        """
        server = self._whois_server(domain)
        try:
            text = self._whois_query(server, domain)
        except OSError as e:
            raise RegistryError(domain, f"WHOIS query to {server} failed: {e}") from e
        return _parse_whois(domain, text)

    def confirm_unregistered(self, domain: str) -> bool | None:
        """Ask WHOIS for a second opinion; ``None`` when WHOIS can't answer."""
        try:
            return not self.whois_lookup(domain).registered
        except RegistryError:
            return None

    def _rdap_lookup(self, domain: str, base: str, *, include_details: bool) -> RegistryInfo:
        try:
            response = self._http.get(f"{base}domain/{domain}", follow_redirects=True)
            if response.status_code == httpx.codes.NOT_FOUND:
                return RegistryInfo(domain=domain, registered=False, source="rdap")
            response.raise_for_status()
            data = _RdapDomain.model_validate_json(response.content)
            return RegistryInfo(
                domain=domain,
                registered=True,
                status=data.status or [],
                expires_at=data.event_date("expiration"),
                last_changed=data.event_date("last changed"),
                registrar=data.registrar(),
                registered_at=data.event_date("registration") if include_details else None,
                nameservers=data.nameserver_names() if include_details else [],
                registrant=data.registrant() if include_details else None,
                source="rdap",
            )
        except (httpx.HTTPError, ValidationError, ValueError) as e:
            raise RegistryError(domain, f"RDAP lookup failed: {e}") from e

    def _rdap_base(self, domain: str) -> str | None:
        now = self._clock()
        stale = (
            self._bootstrap_loaded_at is None
            or now - self._bootstrap_loaded_at > _BOOTSTRAP_TTL_SECONDS
        )
        if stale:
            self._load_bootstrap(domain)
            self._bootstrap_loaded_at = now
        return self._rdap_bases.get(_tld(domain))

    def _load_bootstrap(self, domain: str) -> None:
        try:
            response = self._http.get(_BOOTSTRAP_URL, follow_redirects=True)
            response.raise_for_status()
            services = _RdapBootstrap.model_validate_json(response.content).services
        except (httpx.HTTPError, ValidationError) as e:
            if self._rdap_bases:
                return
            raise RegistryError(domain, f"IANA RDAP bootstrap unavailable: {e}") from e
        bases: dict[str, str] = {}
        for tlds, urls in services:
            if not urls:
                continue
            url = next((u for u in urls if u.startswith("https://")), urls[0])
            for tld in tlds:
                bases[tld.lower()] = url if url.endswith("/") else f"{url}/"
        self._rdap_bases = bases

    def _whois_server(self, domain: str) -> str:
        tld = _tld(domain)
        if tld not in self._whois_servers:
            try:
                answer = self._whois_query(_IANA_WHOIS, tld)
            except OSError as e:
                raise RegistryError(domain, f"IANA WHOIS referral failed: {e}") from e
            match = re.search(r"^whois:\s*(\S+)", answer, re.MULTILINE | re.IGNORECASE)
            self._whois_servers[tld] = match.group(1) if match else None
        server = self._whois_servers[tld]
        if server is None:
            raise RegistryError(domain, f"no RDAP or WHOIS server for .{tld}")
        return server


def _tld(domain: str) -> str:
    return domain.rsplit(".", 1)[-1].lower()


def _parse_whois(domain: str, text: str) -> RegistryInfo:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    lowered = [line.lower() for line in lines]
    if any(line.startswith(_FREE_MARKERS) for line in lowered):
        return RegistryInfo(domain=domain, registered=False, source="whois")
    if not any(line.startswith(_REGISTERED_PREFIXES) for line in lowered):
        raise RegistryError(domain, f"unrecognised WHOIS answer: {lines[:1]}")
    status: list[str] = []
    expires_at = last_changed = None
    registrar = None
    for line, low in zip(lines, lowered, strict=True):
        value = line.split(":", 1)[1].strip() if ":" in line else ""
        if low.startswith(_STATUS_PREFIXES) and value:
            status.append(_epp_to_words(value.split()[0]))
        elif low.startswith(_EXPIRY_PREFIXES) and expires_at is None:
            expires_at = _parse_date(value)
        elif low.startswith(_CHANGED_PREFIXES) and last_changed is None:
            last_changed = _parse_date(value)
        elif low.startswith("registrar:") and registrar is None:
            registrar = value or None
    return RegistryInfo(
        domain=domain,
        registered=True,
        status=status,
        expires_at=expires_at,
        last_changed=last_changed,
        registrar=registrar,
        source="whois",
    )


def _epp_to_words(code: str) -> str:
    """Turn an EPP code like ``pendingDelete`` into RDAP's ``pending delete``."""
    return re.sub(r"(?<!^)(?=[A-Z])", " ", code).lower()


def _parse_date(value: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(value.strip())
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)

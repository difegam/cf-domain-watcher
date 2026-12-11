"""Validated field types shared by the settings and the CLI.

Exports ``CloudflareAccountId``, ``CurrencyCode``, ``DomainName``, ``Mailbox``,
``NonNegativeSeconds``, ``Port``, ``PositiveSeconds`` and ``normalize_domain``.
"""

import re
from typing import Annotated, Final

from pydantic import AfterValidator, Field, StringConstraints
from pydantic.networks import validate_email

__all__: list[str] = [
    "CloudflareAccountId",
    "CurrencyCode",
    "DomainName",
    "Mailbox",
    "NonNegativeSeconds",
    "Port",
    "PositiveSeconds",
    "normalize_domain",
]

_MAX_DOMAIN_LENGTH: Final = 253
_LABEL: Final = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?")


def normalize_domain(value: str) -> str:
    """Lower-case a domain, strip whitespace and any trailing dot, and punycode it.

    Raises:
        ValueError: If the name is not a valid domain name.
    """
    name = value.strip().lower().rstrip(".").encode("idna").decode("ascii")
    labels = name.split(".")
    if len(name) > _MAX_DOMAIN_LENGTH or len(labels) < 2 or not all(map(_LABEL.fullmatch, labels)):
        raise ValueError(f"{value!r} is not a valid domain name")
    return name


def _check_mailbox(value: str) -> str:
    validate_email(value)
    return value


type DomainName = Annotated[str, AfterValidator(normalize_domain)]
type CurrencyCode = Annotated[
    str, StringConstraints(strip_whitespace=True, to_upper=True, min_length=3, max_length=3)
]
type CloudflareAccountId = Annotated[
    str, StringConstraints(strip_whitespace=True, to_lower=True, pattern=r"^[0-9a-fA-F]{32}$")
]
type Mailbox = Annotated[str, AfterValidator(_check_mailbox)]
type Port = Annotated[int, Field(ge=1, le=65535)]
type PositiveSeconds = Annotated[float, Field(gt=0, allow_inf_nan=False)]
type NonNegativeSeconds = Annotated[float, Field(ge=0, allow_inf_nan=False)]

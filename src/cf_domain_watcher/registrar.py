"""Check, price and register domains through the Cloudflare Registrar API.

Exports ``Availability``, ``Decision``, ``RegState``, ``Registrar``, ``decide`` and
``make_registrar``. ``decide`` is the single place that enforces the price limit.
"""

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from itertools import batched
from typing import TYPE_CHECKING, Final, Protocol

from cloudflare import Cloudflare
from pydantic import BaseModel, ConfigDict, Field

from cf_domain_watcher.fields import CurrencyCode

if TYPE_CHECKING:
    from cf_domain_watcher.config import Settings

__all__: list[str] = [
    "Availability",
    "Decision",
    "RegState",
    "Registrar",
    "decide",
    "make_registrar",
]

_CHECK_BATCH: Final = 20
_TIMEOUT_SECONDS: Final = 60.0


class _SdkPricing(Protocol):
    @property
    def currency(self) -> str: ...
    @property
    def registration_cost(self) -> str: ...


class _SdkDomain(Protocol):
    @property
    def name(self) -> str: ...
    @property
    def registrable(self) -> bool: ...
    @property
    def tier(self) -> str | None: ...
    @property
    def reason(self) -> str | None: ...
    @property
    def pricing(self) -> _SdkPricing | None: ...


class _SdkError(Protocol):
    @property
    def message(self) -> str: ...


class _SdkWorkflow(Protocol):
    @property
    def state(self) -> str: ...
    @property
    def completed(self) -> bool: ...
    @property
    def error(self) -> _SdkError | None: ...
    @property
    def context(self) -> dict[str, object] | None: ...


class Availability(BaseModel):
    """One domain's real-time availability and first-year price."""

    model_config = ConfigDict(frozen=True)

    domain: str = Field(description="Fully qualified domain name.")
    registrable: bool = Field(description="Cloudflare can register it via the API now.")
    tier: str | None = Field(default=None, description="'standard' or 'premium'.")
    reason: str | None = Field(default=None, description="Why it is not registrable.")
    currency: CurrencyCode | None = Field(default=None, description="Currency of the price.")
    price: Decimal | None = Field(
        default=None, allow_inf_nan=False, description="First-year registration cost."
    )


class Decision(StrEnum):
    """What to do about a domain given its availability and the price limit."""

    BUY = "BUY"
    UNAVAILABLE = "UNAVAILABLE"
    PREMIUM = "PREMIUM"
    CURRENCY_MISMATCH = "CURRENCY_MISMATCH"
    OVER_LIMIT = "OVER_LIMIT"
    UNKNOWN_TIER = "UNKNOWN_TIER"


class RegState(BaseModel):
    """Progress of a registration workflow."""

    model_config = ConfigDict(frozen=True)

    state: str = Field(description="pending, in_progress, action_required, blocked, ...")
    completed: bool = Field(description="True once the workflow reached a terminal state.")
    error: str | None = Field(default=None, description="Error message on failure.")
    context: dict[str, object] | None = Field(default=None, description="Workflow details.")


def decide(availability: Availability, *, max_price: Decimal, currency: str) -> Decision:
    """Decide whether ``availability`` may be bought within ``max_price`` ``currency``."""
    a = availability
    if a.tier == "premium" or a.reason == "domain_premium":
        return Decision.PREMIUM
    if not a.registrable:
        return Decision.UNAVAILABLE
    if a.tier != "standard":
        return Decision.UNKNOWN_TIER
    if a.currency != currency:
        return Decision.CURRENCY_MISMATCH
    if a.price is None or a.price > max_price:
        return Decision.OVER_LIMIT
    return Decision.BUY


class Registrar:
    """Thin wrapper over the SDK's live or sandbox registrar resource."""

    def __init__(
        self,
        client: Cloudflare,
        *,
        account_id: str,
        sandbox: bool,
        years: int,
        auto_renew: bool,
        buy_client: Cloudflare | None = None,
    ) -> None:
        buyer = buy_client or client
        self._api = client.registrar_sandbox if sandbox else client.registrar
        self._buy_api = buyer.registrar_sandbox if sandbox else buyer.registrar
        self._account_id = account_id
        self._years = years
        self._auto_renew = auto_renew

    def check(self, domains: list[str]) -> dict[str, Availability]:
        """Check availability for every domain; domains Cloudflare omits count as unavailable."""
        found: dict[str, Availability] = {}
        for batch in batched(domains, _CHECK_BATCH, strict=False):
            response = self._api.check(account_id=self._account_id, domains=list(batch))
            for item in response.domains:
                found[item.name] = _to_availability(item)
        return {
            d: found.get(
                d, Availability(domain=d, registrable=False, reason="missing_from_response")
            )
            for d in domains
        }

    def register(self, domain: str) -> RegState:
        """Start a billable registration for ``domain``; the server answers before it finishes."""
        workflow = self._buy_api.registrations.create(
            account_id=self._account_id,
            domain_name=domain,
            years=self._years,
            auto_renew=self._auto_renew,
            prefer="respond-async",
        )
        return _to_state(workflow)

    def status(self, domain: str) -> RegState:
        """Fetch the current state of the registration workflow for ``domain``."""
        return _to_state(self._api.registration_status.get(domain, account_id=self._account_id))


def make_registrar(settings: Settings) -> Registrar:
    """Build a ``Registrar`` from settings.

    Raises:
        ValueError: When the Cloudflare token or account ID is not set.
    """
    token, account_id = settings.cf_api_token, settings.cf_account_id
    if token is None or account_id is None:
        raise ValueError("CFDW_CF_API_TOKEN and CFDW_CF_ACCOUNT_ID are required")
    client = Cloudflare(api_token=token.get_secret_value(), timeout=_TIMEOUT_SECONDS)
    return Registrar(
        client,
        account_id=account_id,
        sandbox=settings.cf_sandbox,
        years=settings.years,
        auto_renew=settings.auto_renew,
        buy_client=client.with_options(max_retries=0),
    )


def _to_availability(item: _SdkDomain) -> Availability:
    pricing = item.pricing
    price: Decimal | None = None
    if pricing is not None:
        try:
            cost = Decimal(pricing.registration_cost)
        except InvalidOperation:
            cost = None
        price = cost if cost is not None and cost.is_finite() else None
    return Availability(
        domain=item.name,
        registrable=item.registrable,
        tier=item.tier,
        reason=item.reason,
        currency=pricing.currency if pricing is not None else None,
        price=price,
    )


def _to_state(workflow: _SdkWorkflow) -> RegState:
    error = workflow.error
    return RegState(
        state=workflow.state,
        completed=workflow.completed,
        error=error.message if error is not None else None,
        context=workflow.context,
    )

"""Load runtime configuration from ``CFDW_*`` environment variables or a ``.env`` file.

Exports ``Settings`` and ``normalize_domain``.
"""

from decimal import Decimal

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

__all__: list[str] = ["Settings", "normalize_domain"]


class Settings(BaseSettings):
    """Configuration for the watcher and the ``info`` command."""

    model_config = SettingsConfigDict(
        env_prefix="CFDW_", env_file=".env", env_ignore_empty=True, extra="ignore"
    )

    cf_api_token: SecretStr | None = Field(
        default=None, description="Cloudflare API token (Registrar Domains Admin)."
    )
    cf_account_id: str | None = Field(default=None, description="Cloudflare account ID.")
    cf_sandbox: bool = Field(default=False, description="Use the Registrar sandbox.")

    max_price: Decimal | None = Field(default=None, description="Highest first-year price to pay.")
    currency: str = Field(default="USD", description="Currency that max_price is in.")
    dry_run: bool = Field(default=True, description="Report what would be bought, buy nothing.")
    years: int = Field(default=1, ge=1, le=10, description="Registration term in years.")
    auto_renew: bool = Field(default=True, description="Enable auto-renew once bought.")

    slow_interval: float = Field(
        default=43200, gt=0, description="Seconds between checks while active."
    )
    medium_interval: float = Field(
        default=3600, gt=0, description="Seconds between checks once expired."
    )
    fast_interval: float = Field(
        default=30, gt=0, description="Seconds between checks near release."
    )

    notify_url: str | None = Field(default=None, description="Webhook that receives a text POST.")
    smtp_host: str | None = Field(default=None, description="SMTP server for email alerts.")
    smtp_port: int = Field(default=587, description="SMTP port (STARTTLS).")
    smtp_user: str | None = Field(default=None, description="SMTP username.")
    smtp_password: SecretStr | None = Field(default=None, description="SMTP password.")
    resend_api_key: SecretStr | None = Field(default=None, description="Resend API key (re_...).")
    email_from: str | None = Field(default=None, description="Sender address for email alerts.")
    email_to: str | None = Field(default=None, description="Comma-separated recipient addresses.")
    heartbeat_interval: float = Field(
        default=604800, ge=0, description="Seconds between 'still watching' messages; 0 = off."
    )

    def email_recipients(self) -> list[str]:
        """Return the ``email_to`` addresses as a list."""
        return [a.strip() for a in (self.email_to or "").split(",") if a.strip()]

    def missing_for_purchase(self) -> list[str]:
        """Name the settings ``watch`` needs that are not set."""
        required = {
            "CFDW_CF_API_TOKEN": self.cf_api_token,
            "CFDW_CF_ACCOUNT_ID": self.cf_account_id,
            "CFDW_MAX_PRICE": self.max_price,
        }
        return [name for name, value in required.items() if value is None]


def normalize_domain(domain: str) -> str:
    """Lower-case a domain, strip whitespace and any trailing dot, and punycode it.

    Raises:
        UnicodeError: If the name is not a valid IDNA domain name.
    """
    return domain.strip().lower().rstrip(".").encode("idna").decode("ascii")

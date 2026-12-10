"""Load runtime configuration from ``CFDW_*`` environment variables or a ``.env`` file.

Exports ``Settings`` and ``normalize_domain``.
"""

from decimal import Decimal
from pathlib import Path
from typing import Annotated, Final

from pydantic import BeforeValidator, EmailStr, Field, HttpUrl, Secret, SecretStr
from pydantic_settings import (
    BaseSettings,
    NoDecode,
    PydanticBaseSettingsSource,
    SettingsConfigDict,
)

from cf_domain_watcher.fields import (
    CloudflareAccountId,
    CurrencyCode,
    DomainName,
    Mailbox,
    NonNegativeSeconds,
    Port,
    PositiveSeconds,
    normalize_domain,
)
from cf_domain_watcher.secrets import FileEnvSource

__all__: list[str] = ["Settings", "normalize_domain"]

_SECRET_FIELDS: Final = frozenset(
    {"cf_api_token", "smtp_password", "resend_api_key", "notify_url", "healthcheck_url"}
)
# Docker creates /run/secrets only when a secret is mounted, and pydantic-settings warns without it.
_SECRETS_DIR: Final = Path("/run/secrets")


def _split_commas(value: object) -> object:
    if isinstance(value, str):
        return [part.strip() for part in value.split(",") if part.strip()]
    return value


class Settings(BaseSettings):
    """Configuration for the watcher and the ``info`` command."""

    model_config = SettingsConfigDict(
        env_prefix="CFDW_",
        env_file=".env",
        env_ignore_empty=True,
        extra="ignore",
        secrets_dir=_SECRETS_DIR if _SECRETS_DIR.is_dir() else None,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls: type[BaseSettings],
        init_settings: PydanticBaseSettingsSource,
        env_settings: PydanticBaseSettingsSource,
        dotenv_settings: PydanticBaseSettingsSource,
        file_secret_settings: PydanticBaseSettingsSource,
    ) -> tuple[PydanticBaseSettingsSource, ...]:
        """Order sources: arguments, environment, ``.env``, ``*_FILE`` files, secrets directory."""
        return (
            init_settings,
            env_settings,
            dotenv_settings,
            FileEnvSource(settings_cls, _SECRET_FIELDS, prefix="CFDW_"),
            file_secret_settings,
        )

    domains: Annotated[list[DomainName], NoDecode, BeforeValidator(_split_commas)] = Field(
        default_factory=list, description="Comma-separated domains to watch."
    )

    cf_api_token: SecretStr | None = Field(
        default=None, description="Cloudflare API token (Registrar Domains Admin)."
    )
    cf_account_id: CloudflareAccountId | None = Field(
        default=None, description="Cloudflare account ID."
    )
    cf_sandbox: bool = Field(default=False, description="Use the Registrar sandbox.")

    max_price: Decimal | None = Field(
        default=None, gt=0, description="Highest first-year price to pay."
    )
    currency: CurrencyCode = Field(default="USD", description="Currency that max_price is in.")
    dry_run: bool = Field(default=True, description="Report what would be bought, buy nothing.")
    years: int = Field(default=1, ge=1, le=10, description="Registration term in years.")
    auto_renew: bool = Field(default=True, description="Enable auto-renew once bought.")

    slow_interval: PositiveSeconds = Field(
        default=43200, description="Seconds between checks while active."
    )
    medium_interval: PositiveSeconds = Field(
        default=3600, description="Seconds between checks once expired."
    )
    fast_interval: PositiveSeconds = Field(
        default=30, description="Seconds between checks near release."
    )

    notify_url: Secret[HttpUrl] | None = Field(
        default=None, description="Webhook that receives a text POST."
    )
    healthcheck_url: Secret[HttpUrl] | None = Field(
        default=None,
        description="Healthchecks.io or Uptime Kuma push URL, pinged after every check.",
    )
    smtp_host: str | None = Field(default=None, description="SMTP server for email alerts.")
    smtp_port: Port = Field(default=587, description="SMTP port (STARTTLS).")
    smtp_user: str | None = Field(default=None, description="SMTP username.")
    smtp_password: SecretStr | None = Field(default=None, description="SMTP password.")
    resend_api_key: SecretStr | None = Field(default=None, description="Resend API key (re_...).")
    email_from: Mailbox | None = Field(default=None, description="Sender address for email alerts.")
    email_to: Annotated[list[EmailStr], NoDecode, BeforeValidator(_split_commas)] = Field(
        default_factory=list, description="Comma-separated recipient addresses."
    )
    heartbeat_interval: NonNegativeSeconds = Field(
        default=604800,
        description="Seconds between 'still watching' messages; 0 = off.",
    )

    def missing_for_purchase(self) -> list[str]:
        """Name the settings ``watch`` needs that are not set."""
        required = {
            "CFDW_CF_API_TOKEN": self.cf_api_token,
            "CFDW_CF_ACCOUNT_ID": self.cf_account_id,
            "CFDW_MAX_PRICE": self.max_price,
        }
        return [name for name, value in required.items() if value is None]

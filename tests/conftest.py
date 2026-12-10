"""Shared fixtures for the test suite."""

from decimal import Decimal

import pytest

from cf_domain_watcher.config import Settings


def make_settings(**overrides) -> Settings:
    """Build Settings without reading the environment or a .env file."""
    values = {
        "cf_api_token": "tok",
        "cf_account_id": "0123456789abcdef0123456789abcdef",
        "max_price": Decimal(15),
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@pytest.fixture
def settings_factory():
    return make_settings

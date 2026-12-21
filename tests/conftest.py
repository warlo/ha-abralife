"""Shared fixtures for the Abra tests."""

from __future__ import annotations

import base64
from collections.abc import Generator
import copy
import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.abralife.abra_client import Tokens
from custom_components.abralife.const import (
    CONF_ALLOW_CONTROL,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)

pytest_plugins = "pytest_homeassistant_custom_component"

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations: None) -> None:
    """Let Home Assistant load custom_components/abralife."""


def load_fixture(name: str) -> Any:
    """Load a JSON fixture."""
    return json.loads((FIXTURES / name).read_text())


def make_jwt(claims: dict[str, Any]) -> str:
    """An unsigned JWT with the given claims."""

    def _part(data: dict[str, Any]) -> str:
        raw = json.dumps(data).encode()
        return base64.urlsafe_b64encode(raw).decode().rstrip("=")

    return f"{_part({'alg': 'none'})}.{_part(claims)}.sig"


def make_tokens(
    sub: str = "sub-123", email: str = "user@example.com", refresh: str = "refresh-1"
) -> Tokens:
    """Tokens like Cognito returns them."""
    return Tokens(
        id_token=make_jwt({"sub": sub, "email": email}),
        access_token="access",
        refresh_token=refresh,
        expires_at=9_999_999_999,
    )


@pytest.fixture
def homes() -> list[dict[str, Any]]:
    """API response for homes."""
    return load_fixture("homes.json")


@pytest.fixture
def alarms() -> dict[str, list[dict[str, Any]]]:
    """API response for alarms, by home id."""
    return load_fixture("alarms.json")


@pytest.fixture
def mock_client(
    homes: list[dict[str, Any]], alarms: dict[str, list[dict[str, Any]]]
) -> Generator[MagicMock]:
    """Replace AbraClient in the integration with a mock."""
    with patch("custom_components.abralife.AbraClient", autospec=True) as client_cls:
        client = client_cls.return_value
        client.get_homes.side_effect = lambda: copy.deepcopy(homes)
        client.get_alarms.side_effect = lambda home_id: copy.deepcopy(
            alarms.get(home_id, [])
        )
        client.refresh_token = "refresh-1"
        client.homes_complete = True
        client.client_cls = client_cls
        yield client


@pytest.fixture
def config_entry() -> MockConfigEntry:
    """A configured Abra account."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id="sub-123",
        title="Abra",
        data={"email": "user@example.com", CONF_REFRESH_TOKEN: "refresh-1"},
        options={},
    )


@pytest.fixture
def control_entry(config_entry: MockConfigEntry) -> MockConfigEntry:
    """A config entry with device control turned on."""
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=config_entry.unique_id,
        title=config_entry.title,
        data=dict(config_entry.data),
        options={CONF_ALLOW_CONTROL: True},
    )

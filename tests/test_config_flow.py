"""Tests for the Abra config flow."""

from __future__ import annotations

from collections.abc import Generator
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.config_entries import SOURCE_USER
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.abralife.abra_client import (
    AbraApiError,
    AbraAuthError,
    AbraConnectionError,
    MfaChallenge,
    Tokens,
)
from custom_components.abralife.const import (
    CONF_ALLOW_CONTROL,
    CONF_CODE,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)

from .conftest import make_tokens

USER_INPUT = {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "hunter2"}


@pytest.fixture
def mock_auth() -> Generator[MagicMock]:
    """Mock sign-in."""
    with patch("custom_components.abralife.config_flow.AbraAuth", autospec=True) as cls:
        auth = cls.return_value
        auth.login.return_value = make_tokens()
        yield auth


@pytest.fixture
def mock_flow_client() -> Generator[MagicMock]:
    """Mock the API check the flow does after sign-in."""
    with patch(
        "custom_components.abralife.config_flow.AbraClient", autospec=True
    ) as cls:
        client = cls.return_value
        client.get_homes = AsyncMock(return_value=[{"id": "home-1"}])
        yield client


@pytest.fixture(autouse=True)
def no_setup() -> Generator[None]:
    """Don't set up the integration after the flow creates an entry."""
    with patch("custom_components.abralife.async_setup_entry", return_value=True):
        yield


async def test_user_flow(
    hass: HomeAssistant, mock_auth: MagicMock, mock_flow_client: MagicMock
) -> None:
    """Sign in and create an entry that stores only the refresh token."""
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "user"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Abra"  # not the e-mail: titles end up in logs
    assert result["data"] == {
        CONF_EMAIL: "user@example.com",
        CONF_REFRESH_TOKEN: "refresh-1",
    }
    assert CONF_PASSWORD not in result["data"]
    assert result["result"].unique_id == "sub-123"
    mock_auth.login.assert_awaited_once_with("user@example.com", "hunter2")


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (AbraAuthError("bad", "NotAuthorizedException"), "invalid_auth"),
        (AbraAuthError("confirm", "UserNotConfirmedException"), "not_confirmed"),
        (AbraAuthError("reset", "PasswordResetRequiredException"), "password_reset"),
        (AbraAuthError("setup", "MFA_SETUP"), "mfa_setup_required"),
        (AbraConnectionError("down"), "cannot_connect"),
        (RuntimeError("boom"), "unknown"),
    ],
)
async def test_user_flow_errors(
    hass: HomeAssistant,
    mock_auth: MagicMock,
    mock_flow_client: MagicMock,
    side_effect: Exception,
    error: str,
) -> None:
    """Errors show on the form, and the flow can recover."""
    mock_auth.login.side_effect = side_effect
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": error}

    mock_auth.login.side_effect = None
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_mfa_flow(
    hass: HomeAssistant, mock_auth: MagicMock, mock_flow_client: MagicMock
) -> None:
    """An MFA challenge asks for a code."""
    challenge = MfaChallenge("SMS_MFA", "session", "uid", "+47 *****123")
    mock_auth.login.return_value = challenge
    mock_auth.respond_to_mfa.side_effect = [
        AbraAuthError("wrong", "CodeMismatchException"),
        make_tokens(),
    ]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.FORM
    assert result["step_id"] == "mfa"
    assert result["description_placeholders"] == {"destination": "+47 *****123"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "000000"}
    )
    assert result["errors"] == {"base": "invalid_code"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    mock_auth.respond_to_mfa.assert_awaited_with(challenge, "123456")


async def test_no_api_access(
    hass: HomeAssistant, mock_auth: MagicMock, mock_flow_client: MagicMock
) -> None:
    """Sign-in works but AppSync refuses the account."""
    mock_flow_client.get_homes.side_effect = AbraAuthError("401", "Unauthorized")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "no_api_access"


async def test_already_configured(
    hass: HomeAssistant,
    mock_auth: MagicMock,
    mock_flow_client: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """The same account can't be added twice."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def test_reauth(
    hass: HomeAssistant,
    mock_auth: MagicMock,
    mock_flow_client: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Reauth asks for the password and stores the new refresh token."""
    config_entry.add_to_hass(hass)
    mock_auth.login.return_value = make_tokens(refresh="refresh-new")

    result = await config_entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["email"] == "user@example.com"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_EMAIL: "user@example.com", CONF_PASSWORD: "new-password"},
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-new"
    mock_auth.login.assert_awaited_with("user@example.com", "new-password")


async def test_reauth_wrong_account(
    hass: HomeAssistant,
    mock_auth: MagicMock,
    mock_flow_client: MagicMock,
    config_entry: MockConfigEntry,
) -> None:
    """Reauth with another account is refused."""
    config_entry.add_to_hass(hass)
    mock_auth.login.return_value = make_tokens(sub="someone-else")

    result = await config_entry.start_reauth_flow(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "other@example.com", CONF_PASSWORD: "pw"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-1"


async def test_options_flow(hass: HomeAssistant, config_entry: MockConfigEntry) -> None:
    """Options set the interval and turn control on."""
    config_entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(config_entry.entry_id)
    assert result["type"] is FlowResultType.FORM

    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {CONF_SCAN_INTERVAL: 120.0, CONF_ALLOW_CONTROL: True}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert config_entry.options == {CONF_SCAN_INTERVAL: 120, CONF_ALLOW_CONTROL: True}


async def test_mfa_authenticator_app_form(
    hass: HomeAssistant, mock_auth: MagicMock, mock_flow_client: MagicMock
) -> None:
    """An authenticator-app challenge gets its own form (nothing was sent)."""
    mock_auth.login.return_value = MfaChallenge("SOFTWARE_TOKEN_MFA", "s", "uid")
    mock_auth.respond_to_mfa.return_value = make_tokens()
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["step_id"] == "mfa_totp"

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY


async def test_mfa_session_expired(
    hass: HomeAssistant, mock_auth: MagicMock, mock_flow_client: MagicMock
) -> None:
    """Cognito's 3-minute MFA session ran out: start again."""
    mock_auth.login.return_value = MfaChallenge("SMS_MFA", "s", "uid", "+47***")
    mock_auth.respond_to_mfa.side_effect = AbraAuthError(
        "Invalid session", "NotAuthorizedException"
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_CODE: "123456"}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "mfa_expired"


@pytest.mark.parametrize(
    ("side_effect", "reason"),
    [
        (AbraConnectionError("down"), "cannot_connect"),
        (AbraApiError("boom"), "api_error"),
    ],
)
async def test_api_check_after_sign_in_fails(
    hass: HomeAssistant,
    mock_auth: MagicMock,
    mock_flow_client: MagicMock,
    side_effect: Exception,
    reason: str,
) -> None:
    """Signing in worked, but reading data did not."""
    mock_flow_client.get_homes.side_effect = side_effect
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], USER_INPUT
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == reason


async def test_unique_id_without_sub_claim(
    hass: HomeAssistant, mock_auth: MagicMock, mock_flow_client: MagicMock
) -> None:
    """Without a Cognito user id, the lower-cased e-mail identifies the account."""
    mock_auth.login.return_value = Tokens(
        id_token="not-a-jwt", access_token="a", refresh_token="r", expires_at=0
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "User@Example.com", CONF_PASSWORD: "pw"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["result"].unique_id == "user@example.com"

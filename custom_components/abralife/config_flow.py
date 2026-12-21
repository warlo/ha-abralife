"""Config flow for the Abra integration."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD, CONF_SCAN_INTERVAL
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
import voluptuous as vol

from .abra_client import (
    AbraAuth,
    AbraAuthError,
    AbraClient,
    AbraConnectionError,
    AbraError,
    MfaChallenge,
    Tokens,
)
from .const import (
    CONF_ALLOW_CONTROL,
    CONF_CODE,
    CONF_REFRESH_TOKEN,
    DEFAULT_ALLOW_CONTROL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
    MAX_SCAN_INTERVAL,
    MIN_SCAN_INTERVAL,
)

EMAIL_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.EMAIL, autocomplete="username")
)
PASSWORD_SELECTOR = TextSelector(
    TextSelectorConfig(type=TextSelectorType.PASSWORD, autocomplete="current-password")
)

USER_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_EMAIL): EMAIL_SELECTOR,
        vol.Required(CONF_PASSWORD): PASSWORD_SELECTOR,
    }
)
# Same fields as setup: the e-mail is pre-filled but can be corrected.
REAUTH_SCHEMA = USER_SCHEMA
MFA_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CODE): TextSelector(
            TextSelectorConfig(autocomplete="one-time-code")
        )
    }
)


def _error_key(err: AbraAuthError) -> str:
    """Map a Cognito error code to a form error."""
    return {
        "CodeMismatchException": "invalid_code",
        "ExpiredCodeException": "invalid_code",
        "UserNotConfirmedException": "not_confirmed",
        "PasswordResetRequiredException": "password_reset",
        "NEW_PASSWORD_REQUIRED": "password_reset",
        "MFA_SETUP": "mfa_setup_required",
    }.get(err.code, "invalid_auth")


class AbraConfigFlow(ConfigFlow, domain=DOMAIN):
    """Sign in to Abra."""

    VERSION = 1

    def __init__(self) -> None:
        """Start a flow."""
        self._email: str | None = None
        self._auth: AbraAuth | None = None
        self._challenge: MfaChallenge | None = None

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: Any) -> AbraOptionsFlow:
        """Options: polling interval and device control."""
        return AbraOptionsFlow()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for e-mail and password."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip()
            result = await self._login(self._email, user_input[CONF_PASSWORD], errors)
            if result is not None:
                return await self._continue(result)
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(
                USER_SCHEMA, {CONF_EMAIL: self._email or ""}
            ),
            errors=errors,
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """The refresh token stopped working."""
        self._email = entry_data[CONF_EMAIL]
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the password again."""
        errors: dict[str, str] = {}
        if user_input is not None:
            self._email = user_input[CONF_EMAIL].strip()
            result = await self._login(self._email, user_input[CONF_PASSWORD], errors)
            if result is not None:
                return await self._continue(result)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=self.add_suggested_values_to_schema(
                REAUTH_SCHEMA, {CONF_EMAIL: self._email or ""}
            ),
            description_placeholders={"email": self._email or ""},
            errors=errors,
        )

    async def async_step_mfa(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Ask for the one-time code."""
        if self._challenge is None or self._auth is None:
            return self.async_abort(reason="mfa_expired")
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                result = await self._auth.respond_to_mfa(
                    self._challenge, user_input[CONF_CODE]
                )
            except AbraAuthError as err:
                errors["base"] = _error_key(err)
                if errors["base"] == "invalid_auth":
                    # The login session expired (Cognito gives 3 minutes).
                    return self.async_abort(reason="mfa_expired")
            except AbraConnectionError:
                errors["base"] = "cannot_connect"
            except Exception:
                LOGGER.exception("Unexpected error during Abra MFA")
                errors["base"] = "unknown"
            else:
                return await self._continue(result)
        if self._challenge.name == "SOFTWARE_TOKEN_MFA":
            # A code from an authenticator app; nothing was sent anywhere.
            return self.async_show_form(
                step_id="mfa_totp", data_schema=MFA_SCHEMA, errors=errors
            )
        return self.async_show_form(
            step_id="mfa",
            data_schema=MFA_SCHEMA,
            description_placeholders={
                "destination": self._challenge.destination or "-"
            },
            errors=errors,
        )

    # The authenticator-app form has its own text but works the same way.
    async_step_mfa_totp = async_step_mfa

    async def _login(
        self, email: str, password: str, errors: dict[str, str]
    ) -> Tokens | MfaChallenge | None:
        self._auth = AbraAuth(async_get_clientsession(self.hass))
        try:
            return await self._auth.login(email, password)
        except AbraAuthError as err:
            LOGGER.debug("Abra login rejected: %s (%s)", err, err.code)
            errors["base"] = _error_key(err)
        except AbraConnectionError as err:
            LOGGER.debug("Abra login failed: %s", err)
            errors["base"] = "cannot_connect"
        except Exception:
            LOGGER.exception("Unexpected error during Abra login")
            errors["base"] = "unknown"
        return None

    async def _continue(self, result: Tokens | MfaChallenge) -> ConfigFlowResult:
        if isinstance(result, MfaChallenge):
            self._challenge = result
            return await self.async_step_mfa()
        return await self._finish(result)

    async def _finish(self, tokens: Tokens) -> ConfigFlowResult:
        if not self._email or not tokens.refresh_token:
            return self.async_abort(reason="no_api_access")
        await self.async_set_unique_id(tokens.subject or self._email.lower())
        data = {
            CONF_EMAIL: tokens.email or self._email,
            CONF_REFRESH_TOKEN: tokens.refresh_token,
        }

        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data_updates=data
            )
        self._abort_if_unique_id_configured()

        # Check that the account can actually read data through the API.
        client = AbraClient(
            async_get_clientsession(self.hass),
            tokens.refresh_token,
            auth=self._auth,
            tokens=tokens,
        )
        try:
            homes = await client.get_homes()
        except AbraAuthError as err:
            LOGGER.warning("Abra signed in, but the API refused access: %s", err)
            return self.async_abort(reason="no_api_access")
        except AbraConnectionError:
            return self.async_abort(reason="cannot_connect")
        except AbraError as err:
            LOGGER.warning("Abra API error after sign-in: %s", err)
            return self.async_abort(
                reason="api_error", description_placeholders={"error": str(err)}
            )
        LOGGER.debug("Abra account has %d home(s)", len(homes))
        # A neutral title: Home Assistant logs entry titles, and users share
        # logs in public issues. Users can rename the entry.
        return self.async_create_entry(title="Abra", data=data)


class AbraOptionsFlow(OptionsFlow):
    """Change polling interval and turn device control on or off."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show the options form."""
        if user_input is not None:
            user_input[CONF_SCAN_INTERVAL] = int(user_input[CONF_SCAN_INTERVAL])
            return self.async_create_entry(data=user_input)

        options = self.config_entry.options
        schema = vol.Schema(
            {
                vol.Required(
                    CONF_SCAN_INTERVAL,
                    default=options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
                ): NumberSelector(
                    NumberSelectorConfig(
                        min=MIN_SCAN_INTERVAL,
                        max=MAX_SCAN_INTERVAL,
                        step=1,
                        unit_of_measurement="s",
                        mode=NumberSelectorMode.BOX,
                    )
                ),
                vol.Required(
                    CONF_ALLOW_CONTROL,
                    default=options.get(CONF_ALLOW_CONTROL, DEFAULT_ALLOW_CONTROL),
                ): BooleanSelector(),
            }
        )
        return self.async_show_form(step_id="init", data_schema=schema)

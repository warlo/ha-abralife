"""Async client for the Abra (Abralife) cloud API.

Abra exposes a GraphQL API on AWS AppSync, protected by an Amazon Cognito
user pool. This module covers both parts:

* ``AbraAuth`` signs in with Cognito's SRP flow (the same flow the Abra apps
  use), answers MFA challenges and refreshes tokens. The password is used once
  and never stored.
* ``AbraClient`` runs GraphQL queries and device commands with a fresh ID
  token, refreshing it from the refresh token when needed.

The module has no Home Assistant imports, so ``scripts/abra_probe.py`` and the
unit tests can load it on its own. It only needs ``aiohttp``.
"""

from __future__ import annotations

import asyncio
import base64
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
import hashlib
import hmac
import json
import logging
import os
import time
from typing import Any

import aiohttp

_LOGGER = logging.getLogger(__name__)

# Public configuration of the Abra platform. These values are published in
# Abra's developer example app (developer.abralife.com/app) and are not
# secrets: the Cognito app client has no client secret.
REGION = "eu-west-1"
USER_POOL_ID = "eu-west-1_4VBYn5OoK"
CLIENT_ID = "5qp60epsh9koila5nmavsv1hpn"
GRAPHQL_URL = (
    "https://4hmz4jbydjbarli4cogtp2s5yi.appsync-api.eu-west-1.amazonaws.com/graphql"
)

REQUEST_TIMEOUT = 20
# Refresh the ID token this many seconds before it expires.
TOKEN_REFRESH_MARGIN = 300


# --------------------------------------------------------------------------
# Errors
# --------------------------------------------------------------------------


class AbraError(Exception):
    """Base class for Abra errors."""


class AbraConnectionError(AbraError):
    """The Abra cloud could not be reached, timed out or is overloaded."""


class AbraAuthError(AbraError):
    """Credentials, MFA code or refresh token were rejected."""

    def __init__(self, message: str, code: str = "NotAuthorized") -> None:
        super().__init__(message)
        self.code = code


class AbraApiError(AbraError):
    """The API answered, but with an error."""


class AbraValidationError(AbraApiError):
    """The GraphQL document does not match the server schema."""


class AbraCommandError(AbraError):
    """A device or alarm command was rejected."""


# Cognito error types that mean "the user has to do something".
_COGNITO_AUTH_ERRORS = {
    "NotAuthorizedException",
    "UserNotFoundException",
    "PasswordResetRequiredException",
    "UserNotConfirmedException",
    "CodeMismatchException",
    "ExpiredCodeException",
    "InvalidPasswordException",
}
_COGNITO_RETRYABLE_ERRORS = {
    "TooManyRequestsException",
    "LimitExceededException",
    "InternalErrorException",
    "ServiceUnavailable",
}


# --------------------------------------------------------------------------
# Tokens and MFA
# --------------------------------------------------------------------------


def decode_jwt_claims(token: str) -> dict[str, Any]:
    """Return the claims of a JWT without verifying it.

    The token comes straight from Cognito over TLS, and the claims are only
    used for display and as a stable account id.
    """
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except (IndexError, ValueError):
        return {}


@dataclass(frozen=True)
class Tokens:
    """Tokens returned by Cognito."""

    id_token: str
    access_token: str
    refresh_token: str | None
    expires_at: float

    @classmethod
    def from_result(cls, result: dict[str, Any]) -> Tokens:
        """Build from a Cognito ``AuthenticationResult``."""
        return cls(
            id_token=result["IdToken"],
            access_token=result["AccessToken"],
            refresh_token=result.get("RefreshToken"),
            expires_at=time.monotonic() + int(result.get("ExpiresIn", 3600)),
        )

    @property
    def claims(self) -> dict[str, Any]:
        """Claims of the ID token."""
        return decode_jwt_claims(self.id_token)

    @property
    def subject(self) -> str | None:
        """Stable Cognito user id."""
        return self.claims.get("sub")

    @property
    def email(self) -> str | None:
        """E-mail address of the signed-in user."""
        return self.claims.get("email")


# Challenge name -> the ChallengeResponses key that carries the code.
MFA_CHALLENGES = {
    "SOFTWARE_TOKEN_MFA": "SOFTWARE_TOKEN_MFA_CODE",
    "SMS_MFA": "SMS_MFA_CODE",
    "EMAIL_OTP": "EMAIL_OTP_CODE",
}


@dataclass(frozen=True)
class MfaChallenge:
    """Cognito wants a one-time code before it issues tokens."""

    name: str
    session: str
    username: str
    destination: str | None = None


# --------------------------------------------------------------------------
# Cognito SRP (Secure Remote Password)
# --------------------------------------------------------------------------

# RFC 5054 3072-bit group, as used by Cognito and AWS Amplify.
_N_HEX = (
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74020BBEA63B139B2251"
    "4A08798E3404DDEF9519B3CD3A431B302B0A6DF25F14374FE1356D6D51C245E485B576625E7EC6F44C"
    "42E9A637ED6B0BFF5CB6F406B7EDEE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007C"
    "B8A163BF0598DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB9ED52907"
    "7096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3BE39E772C180E86039B2783A2EC"
    "07A28FB5C55DF06F4C52C9DE2BCBF6955817183995497CEA956AE515D2261898FA051015728E5A8AAA"
    "C42DAD33170D04507A33A85521ABDF1CBA64ECFB850458DBEF0A8AEA71575D060C7DB3970F85A6E1E4"
    "C7ABF5AE8CDB0933D71E8C94E04A25619DCEE3D2261AD2EE6BF12FFA06D98A0864D87602733EC86A64"
    "521F2B18177B200CBBE117577A615D6C770988C0BAD946E208E24FA074E5AB3143DB5BFCE0FD108E4B"
    "82D120A93AD2CAFFFFFFFFFFFFFFFF"
)
_G_HEX = "2"
_INFO_BITS = b"Caldera Derived Key"
_DAYS = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
_MONTHS = (
    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
)  # fmt: skip


def _hash_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hex_hash(hex_string: str) -> str:
    return _hash_hex(bytes.fromhex(hex_string))


def pad_hex(value: int) -> str:
    """Hex-encode a positive integer the way Cognito expects.

    The result has an even length and never looks negative (a leading byte of
    0x80 or more gets a 00 prefix).
    """
    hex_str = format(value, "x")
    if len(hex_str) % 2:
        hex_str = "0" + hex_str
    elif hex_str[0] in "89abcdef":
        hex_str = "00" + hex_str
    return hex_str


def _hkdf(ikm: bytes, salt: bytes) -> bytes:
    prk = hmac.new(salt, ikm, hashlib.sha256).digest()
    return hmac.new(prk, _INFO_BITS + b"\x01", hashlib.sha256).digest()[:16]


def cognito_timestamp(now: datetime) -> str:
    """Format a time like ``Sun Dec 6 09:05:03 UTC 2026`` (no zero-padded day)."""
    now = now.astimezone(UTC)
    return (
        f"{_DAYS[now.weekday()]} {_MONTHS[now.month - 1]} {now.day} "
        f"{now:%H:%M:%S} UTC {now.year}"
    )


class SrpSession:
    """Client side of one Cognito SRP sign-in."""

    big_n = int(_N_HEX, 16)
    g = int(_G_HEX, 16)
    k = int(_hex_hash("00" + _N_HEX + "0" + _G_HEX), 16)

    def __init__(self, user_pool_id: str, small_a: int | None = None) -> None:
        self.pool_name = user_pool_id.split("_", 1)[1]
        self.small_a = (
            small_a
            if small_a is not None
            else int.from_bytes(os.urandom(128), "big") % self.big_n
        )
        self.large_a = pow(self.g, self.small_a, self.big_n)
        if self.large_a % self.big_n == 0:  # pragma: no cover - astronomically rare
            raise ValueError("SRP safety check for A failed")

    @property
    def srp_a(self) -> str:
        """Public value A, sent to Cognito."""
        return format(self.large_a, "x")

    def password_key(
        self, user_id: str, password: str, server_b: int, salt: int
    ) -> bytes:
        """Derive the 16-byte key both sides share if the password is right."""
        if server_b % self.big_n == 0:
            raise AbraAuthError("Invalid SRP challenge from Cognito", "InvalidSrpB")
        u = int(_hex_hash(pad_hex(self.large_a) + pad_hex(server_b)), 16)
        if u == 0:
            raise AbraAuthError("Invalid SRP challenge from Cognito", "InvalidSrpU")
        user_hash = _hash_hex(f"{self.pool_name}{user_id}:{password}".encode())
        x = int(_hex_hash(pad_hex(salt) + user_hash), 16)
        g_x = pow(self.g, x, self.big_n)
        secret = pow(server_b - self.k * g_x, self.small_a + u * x, self.big_n)
        return _hkdf(bytes.fromhex(pad_hex(secret)), bytes.fromhex(pad_hex(u)))

    def challenge_responses(
        self, params: dict[str, str], password: str, now: datetime | None = None
    ) -> dict[str, str]:
        """Answer a ``PASSWORD_VERIFIER`` challenge."""
        user_id = params["USER_ID_FOR_SRP"]
        key = self.password_key(
            user_id, password, int(params["SRP_B"], 16), int(params["SALT"], 16)
        )
        timestamp = cognito_timestamp(now or datetime.now(UTC))
        secret_block = params["SECRET_BLOCK"]
        message = (
            self.pool_name.encode()
            + user_id.encode()
            + base64.b64decode(secret_block)
            + timestamp.encode()
        )
        signature = base64.b64encode(
            hmac.new(key, message, hashlib.sha256).digest()
        ).decode()
        return {
            "USERNAME": user_id,
            "PASSWORD_CLAIM_SECRET_BLOCK": secret_block,
            "PASSWORD_CLAIM_SIGNATURE": signature,
            "TIMESTAMP": timestamp,
        }


# --------------------------------------------------------------------------
# Cognito API
# --------------------------------------------------------------------------


class AbraAuth:
    """Sign in to Abra's Cognito user pool."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        *,
        user_pool_id: str = USER_POOL_ID,
        client_id: str = CLIENT_ID,
    ) -> None:
        self._session = session
        self._user_pool_id = user_pool_id
        self._client_id = client_id
        region = user_pool_id.split("_", 1)[0]
        self._url = f"https://cognito-idp.{region}.amazonaws.com/"

    async def _call(self, target: str, payload: dict[str, Any]) -> dict[str, Any]:
        headers = {
            "Content-Type": "application/x-amz-json-1.1",
            "X-Amz-Target": f"AWSCognitoIdentityProviderService.{target}",
        }
        try:
            async with asyncio.timeout(REQUEST_TIMEOUT):
                async with self._session.post(
                    self._url, data=json.dumps(payload), headers=headers
                ) as resp:
                    status = resp.status
                    text = await resp.text()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AbraConnectionError(
                f"Could not reach the Abra login service: {err}"
            ) from err

        try:
            body = json.loads(text) if text else {}
        except ValueError:
            body = {}
        if status < 400:
            return body

        error_type = str(body.get("__type", "")).rsplit("#", 1)[-1]
        message = body.get("message") or body.get("Message") or f"HTTP {status}"
        if error_type in _COGNITO_AUTH_ERRORS:
            raise AbraAuthError(message, error_type)
        if status >= 500 or error_type in _COGNITO_RETRYABLE_ERRORS:
            raise AbraConnectionError(f"Abra login service: {error_type} {message}")
        raise AbraApiError(f"Abra login service: {error_type or status} {message}")

    async def login(self, username: str, password: str) -> Tokens | MfaChallenge:
        """Sign in with e-mail and password."""
        srp = SrpSession(self._user_pool_id)
        start = await self._call(
            "InitiateAuth",
            {
                "AuthFlow": "USER_SRP_AUTH",
                "ClientId": self._client_id,
                "AuthParameters": {"USERNAME": username, "SRP_A": srp.srp_a},
            },
        )
        if start.get("ChallengeName") != "PASSWORD_VERIFIER":
            raise AbraAuthError(
                f"Unexpected login step {start.get('ChallengeName')!r}",
                str(start.get("ChallengeName")),
            )
        responses = srp.challenge_responses(start["ChallengeParameters"], password)
        request: dict[str, Any] = {
            "ChallengeName": "PASSWORD_VERIFIER",
            "ClientId": self._client_id,
            "ChallengeResponses": responses,
        }
        if start.get("Session"):
            request["Session"] = start["Session"]
        result = await self._call("RespondToAuthChallenge", request)
        return await self._advance(result, responses["USERNAME"])

    async def respond_to_mfa(
        self, challenge: MfaChallenge, code: str
    ) -> Tokens | MfaChallenge:
        """Send the one-time code for an MFA challenge."""
        result = await self._call(
            "RespondToAuthChallenge",
            {
                "ChallengeName": challenge.name,
                "ClientId": self._client_id,
                "Session": challenge.session,
                "ChallengeResponses": {
                    "USERNAME": challenge.username,
                    MFA_CHALLENGES[challenge.name]: code.strip(),
                },
            },
        )
        return await self._advance(result, challenge.username)

    async def refresh(self, refresh_token: str) -> Tokens:
        """Get new ID and access tokens from a refresh token."""
        result = await self._call(
            "InitiateAuth",
            {
                "AuthFlow": "REFRESH_TOKEN_AUTH",
                "ClientId": self._client_id,
                "AuthParameters": {"REFRESH_TOKEN": refresh_token},
            },
        )
        auth = result.get("AuthenticationResult")
        if not auth:
            raise AbraAuthError("Token refresh returned no tokens", "NoTokens")
        tokens = Tokens.from_result(auth)
        if not tokens.refresh_token:
            # Without refresh-token rotation, Cognito keeps the old one valid.
            tokens = replace(tokens, refresh_token=refresh_token)
        return tokens

    async def _advance(
        self, result: dict[str, Any], username: str
    ) -> Tokens | MfaChallenge:
        """Handle steps that need no input from the user, then finish."""
        if result.get("ChallengeName") == "SELECT_MFA_TYPE":
            # The account has more than one MFA method; prefer the
            # authenticator app, which needs no SMS.
            params = result.get("ChallengeParameters") or {}
            try:
                options = json.loads(params.get("MFAS_CAN_CHOOSE") or "[]")
            except ValueError:
                options = []
            answer = next(
                (method for method in MFA_CHALLENGES if method in options),
                options[0] if options else "SOFTWARE_TOKEN_MFA",
            )
            username = params.get("USER_ID_FOR_SRP") or username
            result = await self._call(
                "RespondToAuthChallenge",
                {
                    "ChallengeName": "SELECT_MFA_TYPE",
                    "ClientId": self._client_id,
                    "Session": result["Session"],
                    "ChallengeResponses": {"USERNAME": username, "ANSWER": answer},
                },
            )
        return self._finish(result, username)

    @staticmethod
    def _finish(result: dict[str, Any], username: str) -> Tokens | MfaChallenge:
        if result.get("AuthenticationResult"):
            return Tokens.from_result(result["AuthenticationResult"])
        name = result.get("ChallengeName")
        if name in MFA_CHALLENGES:
            params = result.get("ChallengeParameters") or {}
            return MfaChallenge(
                name=name,
                session=result["Session"],
                username=params.get("USER_ID_FOR_SRP") or username,
                destination=params.get("CODE_DELIVERY_DESTINATION"),
            )
        if name == "MFA_SETUP":
            raise AbraAuthError(
                "Finish setting up two-factor authentication in the Abra app first.",
                name,
            )
        if name == "NEW_PASSWORD_REQUIRED":
            raise AbraAuthError(
                "Abra wants you to choose a new password. Sign in to the Abra "
                "app once, then try again.",
                name,
            )
        raise AbraAuthError(f"Unsupported login step {name!r}", str(name))


# --------------------------------------------------------------------------
# GraphQL documents
# --------------------------------------------------------------------------

_ERRORS = """
      errors {
        __typename
        ... on PayloadError { message }
      }"""

# Trait attributes the integration understands. Keep in sync with models.py.
_TRAIT_FRAGMENT = """
fragment AbraTraitFields on Trait {
  traitType
  commands
  attributes {
    __typename
    ... on TraitAttributeIsConnected { editable isConnected reportedAt }
    ... on TraitAttributeGatewayConnected { ethernetConnected wifiConnected cellularConnected }
    ... on TraitAttributeBrightness { editable brightness }
    ... on TraitAttributeColor { editable hue saturation }
    ... on TraitAttributeIsOn { editable isOn }
    ... on TraitAttributeOpenPercent { editable openPercent }
    ... on TraitAttributeCurrentPowerSourceLevel { currentPowerSourceLevel }
    ... on TraitAttributeLowBatteryWarning { lowBatteryWarning }
    ... on TraitAttributeBatteryVoltage { dataType batteryVoltage }
    ... on TraitAttributeMainsVoltage { dataType mainsVoltage }
    ... on TraitAttributeRunningPowerConsumption { dataType runningPowerConsumption }
    ... on TraitAttributeHumidity { humidity humidityIndicator }
    ... on TraitAttributeTemperature { temperature }
    ... on TraitAttributeCo2 { co2 }
    ... on TraitAttributeVoc { dataType voc }
    ... on TraitAttributeAirQuality { dataType airQuality }
    ... on TraitAttributeMotionDetected { lastMotionDetectedAt }
    ... on TraitAttributeIsUnlocked { editable isUnlocked }
    ... on TraitAttributeFault { fault { code name description } }
    ... on TraitAttributeTemperatureSetpoint { editable temperatureSetpoint minSetpoint maxSetpoint }
    ... on TraitAttributeHeatingElementActive { heatingElementActive }
    ... on TraitAttributeAlarm { alarm snoozed }
    ... on TraitAttributeIsArmed { isArmed }
    ... on TraitAttributeWaterValvesConnected { waterValvesConnected }
    ... on TraitAttributeWaterDetectorCableConnected { waterDetectorCableConnected }
    ... on TraitAttributeElectricVehicleCharger {
      editable status chargingStartedAt chargingFinishedAt chargingSessionCost kwhCharged currency
    }
    ... on TraitAttributeEvChargingSpeed { editable evCurrentAmperage evMinAmperage evMaxAmperage }
    ... on TraitAttributeBasicInfo { firmwareVersion model }
  }
}
"""

HOMES_QUERY = (
    _TRAIT_FRAGMENT
    + """
query AbraHomes {
  homes {
    id
    homeInfo { nickname homeType }
    hubs {
      id
      name
      hubType
      productType
      brandName
      firmwareVersion
      serialNumber
      macAddress
      area { areaName }
      waterGuard {
        mode
        showLevel1Warning
        showLevel2Warning
        tamperModeTriggersAt
        overrideModeTriggeredAt
      }
      traits { ...AbraTraitFields }
      devices {
        id
        deviceType
        name
        serialNumber
        firmwareVersion
        manufacturer { name }
        area { areaName }
        traits { ...AbraTraitFields }
      }
    }
  }
}
"""
)

# Fallback that matches the query in Abra's own SDK (v0.2.0). Used only if the
# server rejects HOMES_QUERY, for example after a schema change.
HOMES_QUERY_BASIC = """
query AbraHomesBasic {
  homes {
    id
    homeInfo { nickname homeType }
    hubs {
      id
      name
      firmwareVersion
      serialNumber
      macAddress
      area { areaName }
      waterGuard { mode showLevel1Warning showLevel2Warning }
      traits {
        attributes {
          __typename
          ... on TraitAttributeIsConnected { reportedAt isConnected }
        }
      }
      devices {
        id
        deviceType
        name
        serialNumber
        firmwareVersion
        area { areaName }
        traits {
          commands
          traitType
          attributes {
            __typename
            ... on TraitAttributeIsConnected { reportedAt editable isConnected }
            ... on TraitAttributeBrightness { brightness editable }
            ... on TraitAttributeColor { hue saturation editable }
            ... on TraitAttributeIsOn { editable isOn }
            ... on TraitAttributeOpenPercent { editable openPercent }
            ... on TraitAttributeCurrentPowerSourceLevel { currentPowerSourceLevel }
            ... on TraitAttributeLowBatteryWarning { lowBatteryWarning }
            ... on TraitAttributeHumidity { humidity humidityIndicator }
            ... on TraitAttributeTemperature { temperature }
            ... on TraitAttributeIsUnlocked { editable isUnlocked }
            ... on TraitAttributeTemperatureSetpoint {
              temperatureSetpoint minSetpoint editable maxSetpoint
            }
            ... on TraitAttributeAlarm { snoozed alarm }
            ... on TraitAttributeWaterValvesConnected { waterValvesConnected }
            ... on TraitAttributeElectricVehicleCharger {
              chargingStartedAt chargingFinishedAt chargingSessionCost currency
              editable kwhCharged status
            }
            ... on TraitAttributeEvChargingSpeed {
              editable evCurrentAmperage evMaxAmperage evMinAmperage
            }
            ... on TraitAttributeBasicInfo { firmwareVersion model }
          }
        }
      }
    }
  }
}
"""

_ALARM_FIELDS = "id state triggeredAt snoozeExpiresAt"

ALARMS_QUERY = f"""
query AbraAlarms($homeId: ID!) {{
  alarms(homeId: $homeId) {{
    alarms {{
      __typename
      ... on WaterAlarm {{ {_ALARM_FIELDS} }}
      ... on FireAlarm {{ {_ALARM_FIELDS} }}
      ... on SecurityAlarm {{ {_ALARM_FIELDS} isArmed }}
      ... on ManOverboardAlarm {{ {_ALARM_FIELDS} }}
      ... on BurglarAlarm {{ {_ALARM_FIELDS} }}
    }}
  }}
}}
"""

ALARMS_QUERY_BASIC = f"""
query AbraAlarmsBasic($homeId: ID!) {{
  alarms(homeId: $homeId) {{
    alarms {{
      __typename
      ... on WaterAlarm {{ {_ALARM_FIELDS} }}
      ... on FireAlarm {{ {_ALARM_FIELDS} }}
      ... on SecurityAlarm {{ {_ALARM_FIELDS} }}
      ... on ManOverboardAlarm {{ {_ALARM_FIELDS} }}
      ... on BurglarAlarm {{ {_ALARM_FIELDS} }}
    }}
  }}
}}
"""

ACCOUNT_QUERY = """
query AbraAccount {
  userMyAccount { id email firstName lastName }
}
"""


def _device_mutation(name: str, field: str, arg: str, arg_type: str) -> str:
    return f"""
mutation {name}($deviceId: ID!, $value: {arg_type}) {{
  {field}(deviceId: $deviceId, {arg}: $value) {{
    command {{ id commandState commandType }}{_ERRORS}
  }}
}}
"""


SET_ON_OFF = _device_mutation("AbraSetOnOff", "deviceSetOnOff", "isOn", "Boolean!")
SET_BRIGHTNESS = _device_mutation(
    "AbraSetBrightness", "deviceSetBrightness", "brightness", "Float!"
)
SET_COLOR = _device_mutation(
    "AbraSetColor", "deviceSetColor", "color", "DeviceSetColorInput!"
)
SET_OPEN_PERCENT = _device_mutation(
    "AbraSetOpenPercent", "deviceSetOpenPercent", "openPercent", "Float!"
)
SET_UNLOCKED = _device_mutation(
    "AbraSetUnlocked", "deviceSetUnlocked", "isUnlocked", "Boolean!"
)
ADJUST_SETPOINT = _device_mutation(
    "AbraAdjustSetpoint", "deviceSetTemperatureSetpoint", "delta", "Float!"
)

SET_EV_CHARGING = f"""
mutation AbraSetEvCharging($deviceId: ID!, $value: Boolean!) {{
  deviceSetEvCharging(deviceId: $deviceId, chargingOn: $value) {{
    commandId{_ERRORS}
  }}
}}
"""

INVOKE_COMMAND = f"""
mutation AbraInvokeCommand($deviceId: ID!, $value: DeviceCommandInput!) {{
  deviceInvokeCommand(deviceId: $deviceId, data: $value) {{
    commandId{_ERRORS}
  }}
}}
"""

ALARM_RESOLVE = f"""
mutation AbraAlarmResolve($alarmId: ID!, $snooze: Int) {{
  alarmResolve(alarmId: $alarmId, snoozeDurationSeconds: $snooze) {{
    alarmId{_ERRORS}
  }}
}}
"""

ALARM_SET_ARM = f"""
mutation AbraAlarmSetArm($alarmId: ID!, $isArmed: Boolean!) {{
  alarmSetArm(alarmId: $alarmId, isArmed: $isArmed) {{
    alarmId{_ERRORS}
  }}
}}
"""


# --------------------------------------------------------------------------
# GraphQL client
# --------------------------------------------------------------------------


def _error_text(errors: list[dict[str, Any]]) -> str:
    return "; ".join(
        str(err.get("message") or err.get("errorType") or err) for err in errors
    )


def _is_validation_error(errors: list[dict[str, Any]]) -> bool:
    return any(
        "validation" in str(err.get("errorType", "")).lower()
        or "validation error" in str(err.get("message", "")).lower()
        for err in errors
    )


class AbraClient:
    """Talk to the Abra GraphQL API on behalf of one account."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        refresh_token: str,
        *,
        auth: AbraAuth | None = None,
        tokens: Tokens | None = None,
        graphql_url: str = GRAPHQL_URL,
        on_refresh_token: Callable[[str], None] | None = None,
    ) -> None:
        self._session = session
        self._auth = auth or AbraAuth(session)
        self._refresh_token = refresh_token
        self._tokens = tokens
        self._url = graphql_url
        self._on_refresh_token = on_refresh_token
        self._lock = asyncio.Lock()
        self._use_basic: set[str] = set()
        # False when the last homes response was partial (GraphQL errors next
        # to data). Then devices missing from it may still exist.
        self.homes_complete = False

    @property
    def refresh_token(self) -> str:
        """Current refresh token (it can change if Cognito rotates it)."""
        return self._refresh_token

    async def _id_token(self, *, failed_token: str | None = None) -> str:
        async with self._lock:
            tokens = self._tokens
            if (
                tokens is None
                or (failed_token is not None and tokens.id_token == failed_token)
                or tokens.expires_at - TOKEN_REFRESH_MARGIN <= time.monotonic()
            ):
                tokens = await self._auth.refresh(self._refresh_token)
                if tokens.refresh_token and tokens.refresh_token != self._refresh_token:
                    self._refresh_token = tokens.refresh_token
                    if self._on_refresh_token:
                        self._on_refresh_token(tokens.refresh_token)
                self._tokens = tokens
            return tokens.id_token

    async def graphql(
        self,
        query: str,
        variables: dict[str, Any] | None = None,
        *,
        operation: str = "Abra request",
    ) -> dict[str, Any]:
        """Run a GraphQL document and return its ``data``."""
        data, _errors = await self._graphql(query, variables, operation)
        return data

    async def _graphql(
        self, query: str, variables: dict[str, Any] | None, operation: str
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        """Run a GraphQL document; return ``data`` and any field errors."""
        failed_token: str | None = None
        for attempt in range(2):
            token = await self._id_token(failed_token=failed_token)
            try:
                async with asyncio.timeout(REQUEST_TIMEOUT):
                    async with self._session.post(
                        self._url,
                        json={"query": query, "variables": variables or {}},
                        # AppSync with Cognito user pools takes the raw JWT,
                        # without a "Bearer" prefix. Abra's SDK sends the ID token.
                        headers={"Authorization": token},
                    ) as resp:
                        status = resp.status
                        text = await resp.text()
            except (aiohttp.ClientError, TimeoutError) as err:
                raise AbraConnectionError(
                    f"{operation} could not reach Abra: {err}"
                ) from err

            try:
                body = json.loads(text) if text else {}
            except ValueError:
                body = {}
            errors = [e for e in body.get("errors") or [] if isinstance(e, dict)]

            if status == 401:
                if attempt == 0:
                    _LOGGER.debug("%s got HTTP 401, refreshing token", operation)
                    failed_token = token
                    continue
                raise AbraAuthError(
                    f"{operation} was rejected: {_error_text(errors) or 'HTTP 401'}",
                    "Unauthorized",
                )
            if status == 429 or status >= 500:
                raise AbraConnectionError(f"{operation} failed with HTTP {status}")
            if errors and _is_validation_error(errors):
                raise AbraValidationError(f"{operation}: {_error_text(errors)}")
            data = body.get("data")
            if data is None:
                detail = _error_text(errors) or f"HTTP {status}"
                raise AbraApiError(f"{operation} failed: {detail}")
            if errors:
                # Partial data, for example one device whose resolver failed.
                _LOGGER.debug("%s returned partial data: %s", operation, errors)
            return data, errors
        raise AssertionError("unreachable")  # pragma: no cover

    async def _query(
        self,
        key: str,
        full: str,
        basic: str,
        variables: dict[str, Any] | None,
        operation: str,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        if key not in self._use_basic:
            try:
                return await self._graphql(full, variables, operation)
            except AbraValidationError as err:
                _LOGGER.warning(
                    "Abra rejected the extended '%s' query, using the basic one "
                    "from now on: %s",
                    operation,
                    err,
                )
                self._use_basic.add(key)
        return await self._graphql(basic, variables, operation)

    # Queries -------------------------------------------------------------

    async def get_homes(self) -> list[dict[str, Any]]:
        """Homes with hubs, devices and trait values."""
        data, errors = await self._query(
            "homes", HOMES_QUERY, HOMES_QUERY_BASIC, None, "Load homes"
        )
        if data.get("homes") is None:
            # A failed top-level resolver: not the same as "no homes".
            raise AbraApiError(f"Load homes failed: {_error_text(errors)}")
        self.homes_complete = not errors
        return [home for home in data["homes"] if home]

    async def get_alarms(self, home_id: str) -> list[dict[str, Any]]:
        """Alarms of one home (water, fire, security...)."""
        data, errors = await self._query(
            "alarms",
            ALARMS_QUERY,
            ALARMS_QUERY_BASIC,
            {"homeId": home_id},
            "Load alarms",
        )
        if data.get("alarms") is None and errors:
            raise AbraApiError(f"Load alarms failed: {_error_text(errors)}")
        collection = data.get("alarms") or {}
        return [alarm for alarm in collection.get("alarms") or [] if alarm]

    async def get_account(self) -> dict[str, Any]:
        """The signed-in user's account."""
        data = await self.graphql(ACCOUNT_QUERY, operation="Load account")
        return data.get("userMyAccount") or {}

    # Commands ------------------------------------------------------------

    async def _mutate(
        self, document: str, variables: dict[str, Any], field: str, operation: str
    ) -> dict[str, Any]:
        data = await self.graphql(document, variables, operation=operation)
        payload = data.get(field)
        if payload is None:
            raise AbraCommandError(f"{operation}: Abra returned no result")
        errors = [e for e in payload.get("errors") or [] if e]
        if errors:
            detail = "; ".join(
                str(e.get("message") or e.get("__typename") or e) for e in errors
            )
            raise AbraCommandError(f"{operation} failed: {detail}")
        command = payload.get("command") or {}
        if command.get("commandState") == "FAILED":
            raise AbraCommandError(f"{operation} failed on the device")
        return payload

    async def _device(
        self, document: str, field: str, device_id: str, value: Any, operation: str
    ) -> dict[str, Any]:
        return await self._mutate(
            document, {"deviceId": device_id, "value": value}, field, operation
        )

    async def set_on(self, device_id: str, is_on: bool) -> dict[str, Any]:
        """Turn a device on or off."""
        return await self._device(
            SET_ON_OFF, "deviceSetOnOff", device_id, is_on, "Turn device on/off"
        )

    async def set_brightness(self, device_id: str, brightness: float) -> dict[str, Any]:
        """Set brightness, 0-100."""
        return await self._device(
            SET_BRIGHTNESS,
            "deviceSetBrightness",
            device_id,
            float(max(0, min(100, brightness))),
            "Set brightness",
        )

    async def set_color(
        self, device_id: str, hue: float, saturation: float
    ) -> dict[str, Any]:
        """Set colour: hue 0-360, saturation 0-100."""
        return await self._device(
            SET_COLOR,
            "deviceSetColor",
            device_id,
            {"hue": float(hue), "saturation": float(saturation)},
            "Set colour",
        )

    async def set_open_percent(self, device_id: str, percent: float) -> dict[str, Any]:
        """Open a blind or similar to a position, 0-100."""
        return await self._device(
            SET_OPEN_PERCENT,
            "deviceSetOpenPercent",
            device_id,
            float(max(0, min(100, percent))),
            "Set position",
        )

    async def set_unlocked(self, device_id: str, unlocked: bool) -> dict[str, Any]:
        """Unlock a lock, or open a water valve (Abra models both the same way)."""
        return await self._device(
            SET_UNLOCKED, "deviceSetUnlocked", device_id, unlocked, "Set unlocked"
        )

    async def adjust_setpoint(self, device_id: str, delta: float) -> dict[str, Any]:
        """Change a thermostat setpoint by ``delta`` degrees."""
        return await self._device(
            ADJUST_SETPOINT,
            "deviceSetTemperatureSetpoint",
            device_id,
            float(delta),
            "Adjust setpoint",
        )

    async def set_ev_charging(self, device_id: str, charging: bool) -> dict[str, Any]:
        """Start or stop EV charging."""
        return await self._device(
            SET_EV_CHARGING,
            "deviceSetEvCharging",
            device_id,
            charging,
            "Start/stop charging",
        )

    async def set_ev_charging_speed(
        self, device_id: str, amperage: int
    ) -> dict[str, Any]:
        """Set the EV charging current in amperes."""
        return await self._device(
            INVOKE_COMMAND,
            "deviceInvokeCommand",
            device_id,
            {
                "commandType": "EV_CHARGING_SPEED",
                "evChargingSpeed": {"amperage": int(amperage)},
            },
            "Set charging current",
        )

    async def resolve_alarm(
        self, alarm_id: str, snooze_seconds: int | None = None
    ) -> dict[str, Any]:
        """Resolve (silence) an active alarm."""
        return await self._mutate(
            ALARM_RESOLVE,
            {"alarmId": alarm_id, "snooze": snooze_seconds},
            "alarmResolve",
            "Resolve alarm",
        )

    async def set_alarm_armed(self, alarm_id: str, armed: bool) -> dict[str, Any]:
        """Arm or disarm a security alarm."""
        return await self._mutate(
            ALARM_SET_ARM,
            {"alarmId": alarm_id, "isArmed": armed},
            "alarmSetArm",
            "Arm/disarm alarm",
        )

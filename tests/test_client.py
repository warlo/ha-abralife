"""Tests for the Abra API client against fake Cognito and AppSync servers."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import os
from typing import Any

from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import pytest
from pytest_homeassistant_custom_component.test_util.aiohttp import (
    AiohttpClientMocker,
    AiohttpClientMockResponse,
)

from custom_components.abralife.abra_client import (
    GRAPHQL_URL,
    AbraApiError,
    AbraAuth,
    AbraAuthError,
    AbraClient,
    AbraCommandError,
    MfaChallenge,
    Tokens,
)

from .conftest import make_jwt, make_tokens
from .srp_server import server_key

POOL_ID = "eu-west-1_TESTPOOL"
COGNITO_URL = "https://cognito-idp.eu-west-1.amazonaws.com/"


class FakeCognito:
    """Enough of Cognito's SRP, MFA and refresh API to sign in."""

    def __init__(
        self,
        password: str,
        *,
        mfa: bool = False,
        select_mfa: bool = False,
        mfa_setup: bool = False,
        rotate: bool = False,
    ) -> None:
        self.password = password
        self.mfa = mfa
        self.select_mfa = select_mfa
        self.mfa_setup = mfa_setup
        self.rotate = rotate
        self.user_id = "uid-123"
        self.salt = int.from_bytes(os.urandom(16), "big")
        self.small_b = int.from_bytes(os.urandom(32), "big")
        self.secret_block = base64.b64encode(os.urandom(48)).decode()
        self.key = b""
        self.requests: list[dict[str, Any]] = []

    def _tokens(self, refresh: bool = True) -> dict[str, Any]:
        result = {
            "IdToken": make_jwt({"sub": "sub-123", "email": "user@example.com"}),
            "AccessToken": "access",
            "ExpiresIn": 3600,
            "TokenType": "Bearer",
        }
        if refresh:
            result["RefreshToken"] = "refresh-from-login"
        return {"AuthenticationResult": result}

    @staticmethod
    def _error(url: str, kind: str, message: str) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            "post", url, status=400, json={"__type": kind, "message": message}
        )

    async def __call__(
        self, method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        body = json.loads(data)
        self.requests.append(body)
        if body.get("AuthFlow") == "USER_SRP_AUTH":
            large_a = int(body["AuthParameters"]["SRP_A"], 16)
            large_b, self.key = server_key(
                POOL_ID, self.user_id, self.password, self.salt, large_a, self.small_b
            )
            return AiohttpClientMockResponse(
                "post",
                url,
                json={
                    "ChallengeName": "PASSWORD_VERIFIER",
                    "ChallengeParameters": {
                        "USER_ID_FOR_SRP": self.user_id,
                        "USERNAME": self.user_id,
                        "SRP_B": format(large_b, "x"),
                        "SALT": format(self.salt, "x"),
                        "SECRET_BLOCK": self.secret_block,
                    },
                },
            )
        if body.get("ChallengeName") == "PASSWORD_VERIFIER":
            resp = body["ChallengeResponses"]
            message = (
                b"TESTPOOL"
                + self.user_id.encode()
                + base64.b64decode(self.secret_block)
                + resp["TIMESTAMP"].encode()
            )
            expected = base64.b64encode(
                hmac.new(self.key, message, hashlib.sha256).digest()
            ).decode()
            if resp["PASSWORD_CLAIM_SIGNATURE"] != expected:
                return self._error(
                    url, "NotAuthorizedException", "Incorrect username or password."
                )
            if self.mfa_setup:
                return AiohttpClientMockResponse(
                    "post", url, json={"ChallengeName": "MFA_SETUP", "Session": "s"}
                )
            if self.select_mfa:
                return AiohttpClientMockResponse(
                    "post",
                    url,
                    json={
                        "ChallengeName": "SELECT_MFA_TYPE",
                        "Session": "select-session",
                        "ChallengeParameters": {
                            "MFAS_CAN_CHOOSE": '["SMS_MFA","SOFTWARE_TOKEN_MFA"]',
                            "USER_ID_FOR_SRP": self.user_id,
                        },
                    },
                )
            if self.mfa:
                return self._totp_challenge(url)
            return AiohttpClientMockResponse("post", url, json=self._tokens())
        if body.get("ChallengeName") == "SELECT_MFA_TYPE":
            assert body["Session"] == "select-session"
            assert body["ChallengeResponses"]["ANSWER"] == "SOFTWARE_TOKEN_MFA"
            return self._totp_challenge(url)
        if body.get("ChallengeName") == "SOFTWARE_TOKEN_MFA":
            if body["ChallengeResponses"]["SOFTWARE_TOKEN_MFA_CODE"] != "123456":
                return self._error(url, "CodeMismatchException", "Invalid code.")
            return AiohttpClientMockResponse("post", url, json=self._tokens())
        if body.get("AuthFlow") == "REFRESH_TOKEN_AUTH":
            if body["AuthParameters"]["REFRESH_TOKEN"] == "revoked":
                return self._error(
                    url, "NotAuthorizedException", "Refresh Token has been revoked"
                )
            tokens = self._tokens(refresh=self.rotate)
            if self.rotate:
                tokens["AuthenticationResult"]["RefreshToken"] = "refresh-rotated"
            return AiohttpClientMockResponse("post", url, json=tokens)
        return self._error(url, "InvalidParameterException", "unexpected")

    @staticmethod
    def _totp_challenge(url: str) -> AiohttpClientMockResponse:
        return AiohttpClientMockResponse(
            "post",
            url,
            json={
                "ChallengeName": "SOFTWARE_TOKEN_MFA",
                "Session": "mfa-session",
                "ChallengeParameters": {},
            },
        )


async def test_login_with_srp(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A full SRP sign-in succeeds with the right password."""
    cognito = FakeCognito("hunter2")
    aioclient_mock.post(COGNITO_URL, side_effect=cognito)
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    tokens = await auth.login("user@example.com", "hunter2")

    assert isinstance(tokens, Tokens)
    assert tokens.subject == "sub-123"
    assert tokens.email == "user@example.com"
    assert tokens.refresh_token == "refresh-from-login"
    first = cognito.requests[0]
    assert first["AuthFlow"] == "USER_SRP_AUTH"
    assert first["AuthParameters"]["USERNAME"] == "user@example.com"
    # Cognito needs the target header on every call.
    _, _, _, headers = aioclient_mock.mock_calls[0]
    assert headers["X-Amz-Target"] == "AWSCognitoIdentityProviderService.InitiateAuth"


async def test_login_wrong_password(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A wrong password raises AbraAuthError."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("hunter2"))
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    with pytest.raises(AbraAuthError) as err:
        await auth.login("user@example.com", "wrong")
    assert err.value.code == "NotAuthorizedException"


async def test_login_with_mfa(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """MFA returns a challenge, and the right code returns tokens."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw", mfa=True))
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    challenge = await auth.login("user@example.com", "pw")
    assert isinstance(challenge, MfaChallenge)
    assert challenge.name == "SOFTWARE_TOKEN_MFA"

    with pytest.raises(AbraAuthError) as err:
        await auth.respond_to_mfa(challenge, "000000")
    assert err.value.code == "CodeMismatchException"

    tokens = await auth.respond_to_mfa(challenge, " 123456 ")
    assert isinstance(tokens, Tokens)


async def test_refresh_keeps_refresh_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Without rotation, the old refresh token stays in use."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw"))
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    tokens = await auth.refresh("refresh-1")
    assert tokens.refresh_token == "refresh-1"

    with pytest.raises(AbraAuthError):
        await auth.refresh("revoked")


async def test_graphql_sends_raw_id_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """AppSync gets the ID token without a Bearer prefix."""
    aioclient_mock.post(GRAPHQL_URL, json={"data": {"homes": [{"id": "h1"}]}})
    session = async_get_clientsession(hass)
    tokens = make_tokens()
    client = AbraClient(session, "refresh-1", tokens=tokens)

    homes = await client.get_homes()

    assert homes == [{"id": "h1"}]
    _, _, _, headers = aioclient_mock.mock_calls[-1]
    assert headers["Authorization"] == tokens.id_token


async def test_graphql_refreshes_on_401(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An expired token is refreshed once and the request retried."""
    calls = 0

    async def appsync(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        nonlocal calls
        calls += 1
        if calls == 1:
            return AiohttpClientMockResponse(
                "post",
                url,
                status=401,
                json={"errors": [{"errorType": "UnauthorizedException"}]},
            )
        return AiohttpClientMockResponse("post", url, json={"data": {"homes": []}})

    aioclient_mock.post(GRAPHQL_URL, side_effect=appsync)
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw"))
    session = async_get_clientsession(hass)
    client = AbraClient(
        session,
        "refresh-1",
        auth=AbraAuth(session, user_pool_id=POOL_ID),
        tokens=make_tokens(),
    )

    assert await client.get_homes() == []
    assert calls == 2


async def test_graphql_revoked_refresh_token(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A revoked refresh token surfaces as AbraAuthError."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw"))
    session = async_get_clientsession(hass)
    client = AbraClient(
        session, "revoked", auth=AbraAuth(session, user_pool_id=POOL_ID)
    )

    with pytest.raises(AbraAuthError):
        await client.get_homes()


async def test_falls_back_to_basic_query(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """If Abra's schema rejects the extended query, use the SDK's query."""
    queries: list[str] = []

    async def appsync(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        query = (data or {}).get("query", "")
        queries.append(query)
        if "AbraHomesBasic" not in query:
            return AiohttpClientMockResponse(
                "post",
                url,
                json={
                    "data": None,
                    "errors": [
                        {
                            "message": "Validation error of type FieldUndefined: "
                            "Field 'voc' in type 'TraitAttributeVoc' is undefined"
                        }
                    ],
                },
            )
        return AiohttpClientMockResponse("post", url, json={"data": {"homes": []}})

    aioclient_mock.post(GRAPHQL_URL, side_effect=appsync)
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())

    assert await client.get_homes() == []
    assert await client.get_homes() == []
    # Extended once, then basic twice: the fallback is remembered.
    assert ["AbraHomesBasic" in q for q in queries] == [False, True, True]


async def test_partial_data_is_returned(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Field-level errors with data still return the data."""
    aioclient_mock.post(
        GRAPHQL_URL,
        json={
            "data": {"homes": [{"id": "h1", "hubs": None}]},
            "errors": [{"errorType": "Unauthorized", "path": ["homes", 0, "hubs"]}],
        },
    )
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())
    assert await client.get_homes() == [{"id": "h1", "hubs": None}]


async def test_command_errors_raise(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Errors in a mutation payload raise AbraCommandError."""
    aioclient_mock.post(
        GRAPHQL_URL,
        json={
            "data": {
                "deviceSetUnlocked": {
                    "command": None,
                    "errors": [
                        {
                            "__typename": "TraitNotSupportedForDeviceError",
                            "message": "Trait not supported",
                        }
                    ],
                }
            }
        },
    )
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())
    with pytest.raises(AbraCommandError, match="Trait not supported"):
        await client.set_unlocked("dev-1", True)


async def test_command_variables(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Commands send the right mutation and variables."""
    aioclient_mock.post(
        GRAPHQL_URL,
        json={"data": {"deviceInvokeCommand": {"commandId": "c1", "errors": []}}},
    )
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())
    await client.set_ev_charging_speed("dev-ev", 10)

    _, _, sent, _ = aioclient_mock.mock_calls[-1]
    assert "deviceInvokeCommand" in sent["query"]
    assert sent["variables"] == {
        "deviceId": "dev-ev",
        "value": {
            "commandType": "EV_CHARGING_SPEED",
            "evChargingSpeed": {"amperage": 10},
        },
    }


async def test_select_mfa_type_prefers_authenticator(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """With both SMS and an authenticator set up, the authenticator is chosen."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw", select_mfa=True))
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    challenge = await auth.login("user@example.com", "pw")

    assert isinstance(challenge, MfaChallenge)
    assert challenge.name == "SOFTWARE_TOKEN_MFA"
    assert isinstance(await auth.respond_to_mfa(challenge, "123456"), Tokens)


async def test_mfa_setup_required(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """An account that must set up MFA first gets its own error code."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw", mfa_setup=True))
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    with pytest.raises(AbraAuthError) as err:
        await auth.login("user@example.com", "pw")
    assert err.value.code == "MFA_SETUP"


async def test_rotated_refresh_token_is_reported(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """When Cognito rotates the refresh token, the client keeps and reports it."""
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw", rotate=True))
    aioclient_mock.post(GRAPHQL_URL, json={"data": {"homes": []}})
    session = async_get_clientsession(hass)
    rotated: list[str] = []
    expired = Tokens("id", "access", "refresh-1", expires_at=0)
    client = AbraClient(
        session,
        "refresh-1",
        auth=AbraAuth(session, user_pool_id=POOL_ID),
        tokens=expired,
        on_refresh_token=rotated.append,
    )

    await client.get_homes()

    assert rotated == ["refresh-rotated"]
    assert client.refresh_token == "refresh-rotated"


async def test_repeated_401_is_an_auth_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """If AppSync rejects even a fresh token, it is an auth error (reauth)."""
    aioclient_mock.post(
        GRAPHQL_URL,
        status=401,
        json={"errors": [{"errorType": "UnauthorizedException"}]},
    )
    aioclient_mock.post(COGNITO_URL, side_effect=FakeCognito("pw"))
    session = async_get_clientsession(hass)
    client = AbraClient(
        session,
        "refresh-1",
        auth=AbraAuth(session, user_pool_id=POOL_ID),
        tokens=make_tokens(),
    )
    with pytest.raises(AbraAuthError):
        await client.get_homes()


async def test_homes_null_is_an_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A failed homes resolver is an error, not "no homes"."""
    aioclient_mock.post(
        GRAPHQL_URL,
        json={"data": {"homes": None}, "errors": [{"message": "Resolver failed"}]},
    )
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())
    with pytest.raises(AbraApiError, match="Resolver failed"):
        await client.get_homes()


@pytest.mark.parametrize(
    ("errors", "complete"), [([], True), ([{"message": "hub failed"}], False)]
)
async def test_homes_complete_flag(
    hass: HomeAssistant,
    aioclient_mock: AiohttpClientMocker,
    errors: list[dict[str, Any]],
    complete: bool,
) -> None:
    """Partial responses are flagged, so devices aren't removed on a glitch."""
    aioclient_mock.post(
        GRAPHQL_URL, json={"data": {"homes": [{"id": "h1"}]}, "errors": errors}
    )
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())
    await client.get_homes()
    assert client.homes_complete is complete


async def test_alarms_null_with_errors_is_an_error(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """A failed alarms resolver raises, so the coordinator keeps the old alarms."""
    aioclient_mock.post(
        GRAPHQL_URL,
        json={"data": {"alarms": None}, "errors": [{"message": "denied"}]},
    )
    client = AbraClient(async_get_clientsession(hass), "r", tokens=make_tokens())
    with pytest.raises(AbraApiError):
        await client.get_alarms("h1")


async def test_select_mfa_type_skips_unsupported_method(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """SELECT_MFA_TYPE picks a supported method even if another comes first."""
    cognito = FakeCognito("pw")

    async def handler(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        body = json.loads(data)
        if body.get("ChallengeName") == "PASSWORD_VERIFIER":
            return AiohttpClientMockResponse(
                "post",
                url,
                json={
                    "ChallengeName": "SELECT_MFA_TYPE",
                    "Session": "select-session",
                    "ChallengeParameters": {
                        "MFAS_CAN_CHOOSE": '["WEB_AUTHN","SMS_MFA"]',
                        "USER_ID_FOR_SRP": cognito.user_id,
                    },
                },
            )
        if body.get("ChallengeName") == "SELECT_MFA_TYPE":
            assert body["ChallengeResponses"]["ANSWER"] == "SMS_MFA"
            return AiohttpClientMockResponse(
                "post",
                url,
                json={
                    "ChallengeName": "SMS_MFA",
                    "Session": "sms-session",
                    "ChallengeParameters": {"CODE_DELIVERY_DESTINATION": "+47***"},
                },
            )
        return await cognito(method, url, data)

    aioclient_mock.post(COGNITO_URL, side_effect=handler)
    auth = AbraAuth(async_get_clientsession(hass), user_pool_id=POOL_ID)

    challenge = await auth.login("user@example.com", "pw")

    assert isinstance(challenge, MfaChallenge)
    assert challenge.name == "SMS_MFA"


async def test_concurrent_401_refreshes_once(
    hass: HomeAssistant, aioclient_mock: AiohttpClientMocker
) -> None:
    """Two concurrent requests hitting 401 share a single token refresh."""
    refreshes = 0
    graphql_calls = 0
    both_failed = asyncio.Event()
    fresh_token = make_jwt({"sub": "sub-123", "email": "user@example.com", "n": 2})

    async def cognito_refresh(
        method: str, url: Any, data: Any
    ) -> AiohttpClientMockResponse:
        nonlocal refreshes
        refreshes += 1
        await asyncio.sleep(0)
        return AiohttpClientMockResponse(
            "post",
            url,
            json={
                "AuthenticationResult": {
                    "IdToken": fresh_token,
                    "AccessToken": "access-2",
                    "ExpiresIn": 3600,
                }
            },
        )

    async def appsync(method: str, url: Any, data: Any) -> AiohttpClientMockResponse:
        nonlocal graphql_calls
        graphql_calls += 1
        if not both_failed.is_set():
            if graphql_calls == 2:
                both_failed.set()
            await both_failed.wait()
            return AiohttpClientMockResponse(
                "post",
                url,
                status=401,
                json={"errors": [{"errorType": "UnauthorizedException"}]},
            )
        return AiohttpClientMockResponse(
            "post", url, json={"data": {"alarms": {"alarms": []}}}
        )

    aioclient_mock.post(COGNITO_URL, side_effect=cognito_refresh)
    aioclient_mock.post(GRAPHQL_URL, side_effect=appsync)
    session = async_get_clientsession(hass)
    client = AbraClient(
        session,
        "refresh-1",
        auth=AbraAuth(session, user_pool_id=POOL_ID),
        tokens=make_tokens(),
    )

    results = await asyncio.gather(
        client.get_alarms("home-1"), client.get_alarms("home-2")
    )

    assert results == [[], []]
    assert refreshes == 1
    assert graphql_calls == 4
    _, _, _, headers = aioclient_mock.mock_calls[-1]
    assert headers["Authorization"] == fresh_token

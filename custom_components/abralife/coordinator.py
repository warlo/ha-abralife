"""Polling coordinator for the Abra integration."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from datetime import timedelta
from time import monotonic
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .abra_client import AbraAuthError, AbraClient, AbraError
from .const import (
    COMMAND_PENDING_TIMEOUT,
    COMMAND_REFRESH_DELAYS,
    CONF_ALLOW_CONTROL,
    DEFAULT_ALLOW_CONTROL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    LOGGER,
)
from .models import AbraData, find_attribute

type AbraConfigEntry = ConfigEntry[AbraCoordinator]

# ("device", device_id, attribute type) or ("alarm", alarm_id, "")
type PendingKey = tuple[str, str, str]


def _same(reported: Any, expected: Any) -> bool:
    if isinstance(reported, (int, float)) and isinstance(expected, (int, float)):
        return abs(float(reported) - float(expected)) < 1e-6
    return reported == expected


class AbraCoordinator(DataUpdateCoordinator[AbraData]):
    """Poll all homes, hubs, devices and alarms of one Abra account."""

    config_entry: AbraConfigEntry

    def __init__(
        self, hass: HomeAssistant, entry: AbraConfigEntry, client: AbraClient
    ) -> None:
        """Set up the coordinator."""
        super().__init__(
            hass,
            LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )
        self.client = client
        self.allow_control: bool = entry.options.get(
            CONF_ALLOW_CONTROL, DEFAULT_ALLOW_CONTROL
        )
        self._pending_refreshes: list[CALLBACK_TYPE] = []
        # Values we commanded but the device has not confirmed yet.
        self._pending: dict[PendingKey, tuple[dict[str, Any], float]] = {}
        # Home and hub identifiers already in the device registry (entity.py).
        self.registered_parents: set[tuple[str, str]] = set()

    async def _async_update_data(self) -> AbraData:
        try:
            homes = await self.client.get_homes()
        except AbraAuthError as err:
            raise ConfigEntryAuthFailed(
                translation_domain=DOMAIN, translation_key="auth_failed"
            ) from err
        except AbraError as err:
            raise UpdateFailed(
                translation_domain=DOMAIN,
                translation_key="update_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        previous = self.data
        alarms: dict[str, list[dict[str, Any]]] = {}
        home_ids = [home["id"] for home in homes if home.get("id")]
        results = await asyncio.gather(
            *(self.client.get_alarms(home_id) for home_id in home_ids),
            return_exceptions=True,
        )
        for home_id, result in zip(home_ids, results, strict=True):
            if isinstance(result, asyncio.CancelledError):
                raise result
            if isinstance(result, AbraAuthError):
                raise ConfigEntryAuthFailed(
                    translation_domain=DOMAIN, translation_key="auth_failed"
                ) from result
            if isinstance(result, Exception):
                # Not every home or role can read alarms. Keep what we had.
                LOGGER.debug("Could not load alarms for home %s: %s", home_id, result)
                if previous:
                    alarms[home_id] = [
                        record.data
                        for record in previous.alarms.values()
                        if record.home_id == home_id
                    ]
                continue
            alarms[home_id] = result

        data = AbraData.from_api(homes, alarms)
        self._apply_pending(data)
        return data

    # Pending commands ----------------------------------------------------

    @staticmethod
    def _pending_target(data: AbraData, key: PendingKey) -> dict[str, Any] | None:
        kind, obj_id, typename = key
        if kind == "device":
            record = data.devices.get(obj_id)
            return find_attribute(record.data, typename) if record else None
        alarm = data.alarms.get(obj_id)
        return alarm.data if alarm else None

    def _apply_pending(self, data: AbraData) -> None:
        """Show commanded values until the device confirms them.

        Abra applies commands asynchronously, so a poll right after a command
        can still return the old value. Without this, the UI would jump back,
        and a thermostat (which takes a change, not a target) could get the
        same change twice.
        """
        now = monotonic()
        for key, (values, expires) in list(self._pending.items()):
            target = self._pending_target(data, key)
            if (
                target is None
                or now >= expires
                or all(_same(target.get(k), v) for k, v in values.items())
            ):
                del self._pending[key]
                continue
            target.update(values)

    # Commands ------------------------------------------------------------

    async def async_command(
        self,
        command: Callable[[], Awaitable[Any]],
        *,
        device_id: str | None = None,
        typename: str | None = None,
        alarm_id: str | None = None,
        optimistic: dict[str, Any] | None = None,
    ) -> None:
        """Run a command, show the expected state, and poll again shortly after.

        ``optimistic`` holds the values the device (``device_id`` and
        ``typename``) or alarm (``alarm_id``) should end up with. They are shown
        until a poll confirms them or ``COMMAND_PENDING_TIMEOUT`` passes.
        """
        if not self.allow_control:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="control_disabled"
            )
        try:
            await command()
        except AbraAuthError as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err
        except AbraError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="command_failed",
                translation_placeholders={"error": str(err)},
            ) from err

        key: PendingKey | None = None
        if device_id and typename:
            key = ("device", device_id, typename)
        elif alarm_id:
            key = ("alarm", alarm_id, "")
        if key and optimistic and self.data:
            self._pending[key] = (
                dict(optimistic),
                monotonic() + COMMAND_PENDING_TIMEOUT,
            )
            self._apply_pending(self.data)
            self.async_update_listeners()
        self._schedule_refreshes()

    @callback
    def _schedule_refreshes(self) -> None:
        self._cancel_pending_refreshes()

        @callback
        def _refresh(_now: Any) -> None:
            self.config_entry.async_create_task(self.hass, self.async_request_refresh())

        self._pending_refreshes = [
            async_call_later(self.hass, delay, _refresh)
            for delay in COMMAND_REFRESH_DELAYS
        ]

    @callback
    def _cancel_pending_refreshes(self) -> None:
        for cancel in self._pending_refreshes:
            cancel()
        self._pending_refreshes = []

    async def async_shutdown(self) -> None:
        """Cancel scheduled polls."""
        self._cancel_pending_refreshes()
        await super().async_shutdown()

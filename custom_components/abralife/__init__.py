"""The Abra (Abralife) integration."""

from __future__ import annotations

from homeassistant.const import CONF_SCAN_INTERVAL, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .abra_client import AbraClient
from .const import (
    CONF_ALLOW_CONTROL,
    CONF_REFRESH_TOKEN,
    DEFAULT_ALLOW_CONTROL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import async_sync_devices, current_identifiers

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CLIMATE,
    Platform.COVER,
    Platform.LIGHT,
    Platform.LOCK,
    Platform.NUMBER,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.VALVE,
]


async def async_setup_entry(hass: HomeAssistant, entry: AbraConfigEntry) -> bool:
    """Set up Abra from a config entry."""

    @callback
    def _store_refresh_token(token: str) -> None:
        # Cognito can rotate refresh tokens; keep the newest one.
        hass.config_entries.async_update_entry(
            entry, data={**entry.data, CONF_REFRESH_TOKEN: token}
        )

    client = AbraClient(
        async_get_clientsession(hass),
        entry.data[CONF_REFRESH_TOKEN],
        on_refresh_token=_store_refresh_token,
    )
    coordinator = AbraCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = coordinator

    # Homes and hubs must exist before devices link to them, and devices that
    # left the account are removed. This listener is added before the
    # platforms', so it runs first after every poll.
    async_sync_devices(coordinator)
    entry.async_on_unload(
        coordinator.async_add_listener(lambda: async_sync_devices(coordinator))
    )

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AbraConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_config_entry_device(
    hass: HomeAssistant, entry: AbraConfigEntry, device_entry: dr.DeviceEntry
) -> bool:
    """Let the user delete a device that is no longer on the Abra account."""
    ours = {ident for ident in device_entry.identifiers if ident[0] == DOMAIN}
    return not ours & current_identifiers(entry.runtime_data)


async def _async_options_updated(hass: HomeAssistant, entry: AbraConfigEntry) -> None:
    """Reload when options change (not when only the refresh token changes)."""
    coordinator = entry.runtime_data
    interval = entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
    allow_control = entry.options.get(CONF_ALLOW_CONTROL, DEFAULT_ALLOW_CONTROL)
    if (
        coordinator.update_interval is not None
        and coordinator.update_interval.total_seconds() == interval
        and coordinator.allow_control == allow_control
    ):
        return
    hass.config_entries.async_schedule_reload(entry.entry_id)

"""Diagnostics: a redacted dump of what Abra returns, for bug reports."""

from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_EMAIL
from homeassistant.core import HomeAssistant

from .const import CONF_REFRESH_TOKEN
from .coordinator import AbraConfigEntry

TO_REDACT = {
    CONF_REFRESH_TOKEN,
    CONF_EMAIL,
    "email",
    "title",
    "unique_id",
    "serialNumber",
    "macAddress",
    "imei",
    "ipAddress",
    "firstName",
    "lastName",
    # Home nicknames are often street addresses.
    "nickname",
    "avatarUrl",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AbraConfigEntry
) -> dict[str, Any]:
    """Return diagnostics for a config entry."""
    coordinator = entry.runtime_data
    data = coordinator.data
    return {
        "entry": async_redact_data(entry.as_dict(), TO_REDACT),
        "allow_control": coordinator.allow_control,
        "update_interval": (
            coordinator.update_interval.total_seconds()
            if coordinator.update_interval
            else None
        ),
        "last_update_success": coordinator.last_update_success,
        "homes": async_redact_data(
            list(data.homes.values()) if data else [], TO_REDACT
        ),
        "alarms": async_redact_data(
            [
                {"home_id": record.home_id, **record.data}
                for record in (data.alarms.values() if data else ())
            ],
            TO_REDACT,
        ),
    }

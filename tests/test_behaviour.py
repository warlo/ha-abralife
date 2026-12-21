"""Behaviour over time: commands, follow-up polls, API changes and errors."""

from __future__ import annotations

from datetime import timedelta
from time import monotonic
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    SERVICE_SET_HVAC_MODE,
    SERVICE_SET_TEMPERATURE,
)
from homeassistant.components.light import ATTR_BRIGHTNESS
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    SERVICE_CLOSE_VALVE,
    SERVICE_TURN_ON,
    STATE_UNKNOWN,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.abralife import async_remove_config_entry_device
from custom_components.abralife.abra_client import AbraAuthError
from custom_components.abralife.const import DOMAIN

from .test_entities import _setup, _state, eid

VALVE = "valve.utility_room_main_water_valve"
CLIMATE = "climate.bathroom_bathroom_heating"
PLUG = "switch.kitchen_coffee_machine"


def _attr(homes: list[dict[str, Any]], device_id: str, typename: str) -> dict:
    """An attribute in the homes fixture (which the mock client serves)."""
    for hub in homes[0]["hubs"]:
        for device in hub["devices"]:
            if device["id"] == device_id:
                for trait in device["traits"]:
                    for attr in trait["attributes"]:
                        if attr["__typename"] == typename:
                            return attr
    raise KeyError((device_id, typename))


def _remove_device(homes: list[dict[str, Any]], device_id: str) -> None:
    hub = homes[0]["hubs"][0]
    hub["devices"] = [d for d in hub["devices"] if d["id"] != device_id]


async def _refresh(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()


def _reauth_started(hass: HomeAssistant) -> bool:
    return any(
        flow["context"]["source"] == SOURCE_REAUTH
        for flow in hass.config_entries.flow.async_progress()
    )


async def test_pending_command_survives_stale_poll(
    hass: HomeAssistant,
    mock_client: MagicMock,
    control_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """A poll that still has the old value doesn't undo a command."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "valve", SERVICE_CLOSE_VALVE, {ATTR_ENTITY_ID: eid(hass, VALVE)}, blocking=True
    )
    assert _state(hass, VALVE).state == "closed"

    # The valve is still moving: Abra reports it open.
    await _refresh(hass, control_entry)
    assert _state(hass, VALVE).state == "closed"

    # The valve confirms; the pending value is no longer needed.
    _attr(homes, "dev-valve", "TraitAttributeOpenPercent")["openPercent"] = 0.0
    await _refresh(hass, control_entry)
    assert _state(hass, VALVE).state == "closed"
    assert not control_entry.runtime_data._pending


async def test_pending_command_expires(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """If the device never confirms, the reported state wins after a while."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "valve", SERVICE_CLOSE_VALVE, {ATTR_ENTITY_ID: eid(hass, VALVE)}, blocking=True
    )
    with patch(
        "custom_components.abralife.coordinator.monotonic",
        return_value=monotonic() + 121,
    ):
        await _refresh(hass, control_entry)
    assert _state(hass, VALVE).state == "open"


async def test_thermostat_change_is_not_sent_twice(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """Abra takes a change, not a target. Repeating a target must not add up."""
    await _setup(hass, control_entry)

    async def set_temperature(value: float) -> None:
        await hass.services.async_call(
            "climate",
            SERVICE_SET_TEMPERATURE,
            {ATTR_ENTITY_ID: eid(hass, CLIMATE), ATTR_TEMPERATURE: value},
            blocking=True,
        )

    await set_temperature(21)  # from 23
    mock_client.adjust_setpoint.assert_awaited_once_with("dev-thermostat", -2.0)

    # The thermostat hasn't applied it yet; the poll still says 23.
    await _refresh(hass, control_entry)
    assert _state(hass, CLIMATE).attributes[ATTR_TEMPERATURE] == 21
    await set_temperature(21)
    mock_client.adjust_setpoint.assert_awaited_once()  # nothing new sent

    await set_temperature(22)
    mock_client.adjust_setpoint.assert_awaited_with("dev-thermostat", 1.0)


async def test_follow_up_polls_after_command(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """A command triggers extra polls, which stop when the entry unloads."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: eid(hass, PLUG)}, blocking=True
    )
    polls = mock_client.get_homes.call_count

    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=6))
    await hass.async_block_till_done()
    assert mock_client.get_homes.call_count == polls + 1

    assert await hass.config_entries.async_unload(control_entry.entry_id)
    polls = mock_client.get_homes.call_count
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=90))
    await hass.async_block_till_done()
    assert mock_client.get_homes.call_count == polls


async def test_missing_values_show_as_unknown(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """A value Abra didn't report is unknown, never "locked" or "off"."""
    _attr(homes, "dev-lock", "TraitAttributeIsUnlocked")["isUnlocked"] = None
    _attr(homes, "dev-plug", "TraitAttributeIsOn")["isOn"] = None
    _attr(homes, "dev-ev", "TraitAttributeElectricVehicleCharger")["status"] = "NEW"
    homes[0]["hubs"][0]["traits"][0]["attributes"][0]["isConnected"] = None

    await _setup(hass, config_entry)

    assert _state(hass, "lock.entrance_front_door").state == STATE_UNKNOWN
    assert _state(hass, PLUG).state == STATE_UNKNOWN
    assert _state(hass, "sensor.garage_garage_charger_charger_status").state == (
        STATE_UNKNOWN
    )
    assert (
        _state(hass, "binary_sensor.utility_room_linkbox_connectivity").state
        == STATE_UNKNOWN
    )


async def test_removed_device_is_cleaned_up(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """A device removed from the account goes away, but not on a partial poll."""
    await _setup(hass, config_entry)
    registry = dr.async_get(hass)
    identifier = (DOMAIN, "device_dev-plug")

    def plug_device() -> dr.DeviceEntry | None:
        for device in dr.async_entries_for_config_entry(
            registry, config_entry.entry_id
        ):
            if identifier in device.identifiers:
                return device
        return None

    device = plug_device()
    assert device is not None
    assert not await async_remove_config_entry_device(hass, config_entry, device)

    _remove_device(homes, "dev-plug")
    mock_client.homes_complete = False  # e.g. a resolver error somewhere
    await _refresh(hass, config_entry)
    assert plug_device() is not None
    # The user may delete it by hand now.
    assert await async_remove_config_entry_device(hass, config_entry, device)

    mock_client.homes_complete = True
    await _refresh(hass, config_entry)
    assert plug_device() is None
    assert er.async_get(hass).async_get(eid(hass, PLUG)) is None


async def test_low_brightness_stays_on(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """Brightness 1 of 255 must not round to 0 (off)."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "light",
        SERVICE_TURN_ON,
        {
            ATTR_ENTITY_ID: eid(hass, "light.entrance_entrance_lighting"),
            ATTR_BRIGHTNESS: 1,
        },
        blocking=True,
    )
    mock_client.set_brightness.assert_awaited_with("dev-light", 1)


async def test_set_temperature_with_hvac_mode(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """A mode passed along with the temperature is applied too."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "climate",
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: eid(hass, CLIMATE),
            ATTR_TEMPERATURE: 21,
            ATTR_HVAC_MODE: "off",
        },
        blocking=True,
    )
    mock_client.set_on.assert_awaited_once_with("dev-thermostat", False)
    mock_client.adjust_setpoint.assert_awaited_once_with("dev-thermostat", -2.0)


async def test_hvac_off_not_offered_when_not_switchable(
    hass: HomeAssistant,
    mock_client: MagicMock,
    control_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """A thermostat whose power can't be switched only offers heat."""
    on_off = _attr(homes, "dev-thermostat", "TraitAttributeIsOn")
    on_off["editable"] = False
    on_off["isOn"] = False
    thermostat = next(
        d for d in homes[0]["hubs"][0]["devices"] if d["id"] == "dev-thermostat"
    )
    for trait in thermostat["traits"]:
        if trait["traitType"] == "ON_OFF":
            trait["commands"] = []

    await _setup(hass, control_entry)
    state = _state(hass, CLIMATE)
    assert state.attributes["hvac_modes"] == ["heat"]
    assert state.state == "heat"
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "climate",
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: eid(hass, CLIMATE), ATTR_HVAC_MODE: "off"},
            blocking=True,
        )
    mock_client.set_on.assert_not_called()


async def test_command_auth_error_starts_reauth(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """If Abra rejects the login during a command, ask to sign in again."""
    await _setup(hass, control_entry)
    mock_client.set_on.side_effect = AbraAuthError("revoked")
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "switch", SERVICE_TURN_ON, {ATTR_ENTITY_ID: eid(hass, PLUG)}, blocking=True
        )
    await hass.async_block_till_done()
    assert _reauth_started(hass)


async def test_poll_auth_error_after_setup_starts_reauth(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """A login rejected later (not at startup) also asks to sign in again."""
    await _setup(hass, config_entry)
    mock_client.get_homes.side_effect = AbraAuthError("expired")
    await _refresh(hass, config_entry)
    assert _reauth_started(hass)
    assert config_entry.state is ConfigEntryState.LOADED


async def test_removed_device_reappears(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """A device removed and later paired again gets its entities back."""
    await _setup(hass, config_entry)
    plug_data = next(d for d in homes[0]["hubs"][0]["devices"] if d["id"] == "dev-plug")

    _remove_device(homes, "dev-plug")
    await _refresh(hass, config_entry)
    assert er.async_get(hass).async_get(eid(hass, PLUG)) is None

    homes[0]["hubs"][0]["devices"].append(plug_data)
    await _refresh(hass, config_entry)
    assert _state(hass, PLUG).state == "off"


async def test_hub_water_guard_added_later(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """Water guard entities appear if a hub gains waterGuard after setup."""
    guard = homes[0]["hubs"][0].pop("waterGuard")
    await _setup(hass, config_entry)
    assert (
        hass.states.get(eid(hass, "sensor.utility_room_linkbox_water_guard_mode"))
        is None
    )

    homes[0]["hubs"][0]["waterGuard"] = guard
    await _refresh(hass, config_entry)
    assert (
        _state(hass, "sensor.utility_room_linkbox_water_guard_mode").state == "normal"
    )
    assert (
        _state(hass, "binary_sensor.utility_room_linkbox_water_guard_warning").state
        == "off"
    )

    # If waterGuard disappears on a later poll, warning is unknown, not off.
    homes[0]["hubs"][0]["waterGuard"] = None
    await _refresh(hass, config_entry)
    assert (
        _state(hass, "binary_sensor.utility_room_linkbox_water_guard_warning").state
        == STATE_UNKNOWN
    )


async def test_empty_home_is_cleaned_up(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
    alarms: dict[str, list[dict[str, Any]]],
) -> None:
    """A home that loses all hubs and alarms is removed from the registry."""
    await _setup(hass, config_entry)
    registry = dr.async_get(hass)
    homes[0]["hubs"] = []
    alarms["home-1"] = []
    await _refresh(hass, config_entry)
    ids = {
        ident
        for device in dr.async_entries_for_config_entry(registry, config_entry.entry_id)
        for ident in device.identifiers
    }
    assert (DOMAIN, "home_home-1") not in ids


async def test_unsupported_hvac_mode_rejected_and_same_mode_resent(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """Switchable thermostats reject unsupported modes and resend valid ones."""
    await _setup(hass, control_entry)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            "climate",
            SERVICE_SET_HVAC_MODE,
            {ATTR_ENTITY_ID: eid(hass, CLIMATE), ATTR_HVAC_MODE: "cool"},
            blocking=True,
        )
    mock_client.set_on.assert_not_called()

    # Even though cached state is already "heat", re-sending works for stale state.
    await hass.services.async_call(
        "climate",
        SERVICE_SET_HVAC_MODE,
        {ATTR_ENTITY_ID: eid(hass, CLIMATE), ATTR_HVAC_MODE: "heat"},
        blocking=True,
    )
    mock_client.set_on.assert_awaited_once_with("dev-thermostat", True)


async def test_light_turn_on_resends_when_cached_on(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """Plain turn_on still sends set_on(True) in case cached state is stale."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "light",
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: eid(hass, "light.entrance_entrance_lighting")},
        blocking=True,
    )
    mock_client.set_on.assert_awaited_once_with("dev-light", True)


async def test_monetary_sensor_without_currency_is_unknown(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """EV session cost is unknown when currency is missing."""
    _attr(homes, "dev-ev", "TraitAttributeElectricVehicleCharger")["currency"] = None
    await _setup(hass, config_entry)
    assert (
        _state(hass, "sensor.garage_garage_charger_session_cost").state == STATE_UNKNOWN
    )

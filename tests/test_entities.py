"""Tests for setup, entities and commands."""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

from homeassistant.components.button import SERVICE_PRESS
from homeassistant.components.climate import (
    ATTR_HVAC_ACTION,
    SERVICE_SET_TEMPERATURE,
    HVACAction,
)
from homeassistant.components.cover import ATTR_CURRENT_POSITION
from homeassistant.components.light import ATTR_BRIGHTNESS, ATTR_HS_COLOR
from homeassistant.config_entries import SOURCE_REAUTH, ConfigEntryState
from homeassistant.const import (
    ATTR_ENTITY_ID,
    ATTR_TEMPERATURE,
    CONF_SCAN_INTERVAL,
    SERVICE_CLOSE_VALVE,
    SERVICE_OPEN_VALVE,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    SERVICE_UNLOCK,
    STATE_OFF,
    STATE_ON,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.abralife.abra_client import (
    AbraAuthError,
    AbraCommandError,
    AbraConnectionError,
)
from custom_components.abralife.const import (
    CONF_ALLOW_CONTROL,
    CONF_REFRESH_TOKEN,
    DOMAIN,
)
from custom_components.abralife.diagnostics import async_get_config_entry_diagnostics


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


# Home Assistant 2026 puts the area in new entity ids
# ("valve.utility_room_main_water_valve"); older versions don't
# ("valve.main_water_valve"). Tests use the new form and map it back.
AREA_PREFIXES = (
    "utility_room_",
    "living_room_",
    "entrance_",
    "kitchen_",
    "bathroom_",
    "garage_",
    "bedroom_",
    "office_",
)


def eid(hass: HomeAssistant, entity_id: str) -> str:
    """The entity id as this Home Assistant version names it."""
    if entity_id in hass.states.async_entity_ids() or er.async_get(hass).async_get(
        entity_id
    ):
        return entity_id
    domain, object_id = entity_id.split(".", 1)
    for prefix in AREA_PREFIXES:
        if object_id.startswith(prefix):
            return f"{domain}.{object_id.removeprefix(prefix)}"
    return entity_id


def _state(hass: HomeAssistant, entity_id: str) -> Any:
    entity_id = eid(hass, entity_id)
    state = hass.states.get(entity_id)
    assert state is not None, (
        f"{entity_id} missing; have: {sorted(hass.states.async_entity_ids())}"
    )
    return state


async def test_setup_creates_entities(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """Every device type maps to the right entities and states."""
    await _setup(hass, config_entry)
    assert config_entry.state is ConfigEntryState.LOADED

    # Water guard valve reporting OpenPercent, as real Abra valves do.
    valve = _state(hass, "valve.utility_room_main_water_valve")
    assert valve.state == "open"
    assert valve.attributes["current_position"] == 100
    assert hass.states.get(eid(hass, "cover.utility_room_main_water_valve")) is None
    # SDK-style valve: "unlocked" false means closed.
    assert _state(hass, "valve.utility_room_old_water_valve").state == "closed"
    assert (
        _state(hass, "sensor.utility_room_old_water_valve_valves_connected").state
        == "1"
    )

    # Smoke detector.
    assert _state(hass, "sensor.entrance_hall_smoke_alarm_battery").state == "87"
    assert (
        _state(hass, "binary_sensor.entrance_hall_smoke_alarm_battery").state
        == STATE_OFF
    )
    smoke = _state(hass, "binary_sensor.entrance_hall_smoke_alarm_alarm")
    assert smoke.state == STATE_OFF
    assert smoke.attributes["device_class"] == "smoke"
    assert (
        _state(hass, "binary_sensor.entrance_hall_smoke_alarm_fault").state == STATE_OFF
    )

    # Leak detector with an active alarm, offline and low battery.
    leak = _state(hass, "binary_sensor.kitchen_kitchen_water_sensor_alarm")
    assert leak.state == STATE_ON
    assert leak.attributes["device_class"] == "moisture"
    assert (
        _state(hass, "binary_sensor.kitchen_kitchen_water_sensor_connectivity").state
        == STATE_OFF
    )
    assert (
        _state(hass, "binary_sensor.kitchen_kitchen_water_sensor_battery").state
        == STATE_ON
    )
    assert (
        _state(hass, "sensor.kitchen_kitchen_water_sensor_temperature").state == "19.5"
    )
    assert _state(hass, "sensor.kitchen_kitchen_water_sensor_humidity").state == "55.0"
    cable = _state(hass, "binary_sensor.kitchen_kitchen_water_sensor_sensor_cable")
    assert cable.state == STATE_OFF
    # A leak detector is never mistaken for a valve.
    assert hass.states.get(eid(hass, "valve.kitchen_kitchen_water_sensor")) is None

    # Thermostat.
    climate = _state(hass, "climate.bathroom_bathroom_heating")
    assert climate.state == "heat"
    assert climate.attributes[ATTR_TEMPERATURE] == 23
    assert climate.attributes["current_temperature"] == 22.4
    assert climate.attributes[ATTR_HVAC_ACTION] == HVACAction.HEATING
    assert climate.attributes["hvac_modes"] == ["heat", "off"]
    assert _state(hass, "sensor.bathroom_bathroom_heating_humidity").state == "42"
    # The thermostat's on/off is part of climate, not a separate switch.
    assert hass.states.get(eid(hass, "switch.bathroom_bathroom_heating")) is None

    # Lights.
    light = _state(hass, "light.entrance_entrance_lighting")
    assert light.state == STATE_ON
    assert light.attributes[ATTR_BRIGHTNESS] == 163  # 64 % of 255
    assert light.attributes["supported_color_modes"] == ["brightness"]
    color = _state(hass, "light.living_room_living_room_lamp")
    assert color.state == STATE_OFF
    assert color.attributes["supported_color_modes"] == ["hs"]

    # Plug with power and mains voltage in millivolts.
    plug = _state(hass, "switch.kitchen_coffee_machine")
    assert plug.state == STATE_OFF
    assert plug.attributes["device_class"] == "outlet"
    assert _state(hass, "sensor.kitchen_coffee_machine_power").state == "1200.5"
    voltage = er.async_get(hass).async_get(
        eid(hass, "sensor.kitchen_coffee_machine_mains_voltage")
    )
    assert voltage is not None and voltage.disabled_by is not None  # off by default

    # Lock.
    assert _state(hass, "lock.entrance_front_door").state == "locked"

    # EV charger.
    assert _state(hass, "switch.garage_garage_charger_charging").state == STATE_ON
    assert (
        _state(hass, "sensor.garage_garage_charger_charger_status").state
        == "charging_on"
    )
    assert _state(hass, "sensor.garage_garage_charger_session_energy").state == "13.8"
    cost = _state(hass, "sensor.garage_garage_charger_session_cost")
    assert cost.state == "25.5"
    assert cost.attributes["unit_of_measurement"] == "NOK"
    assert _state(hass, "number.garage_garage_charger_charging_current").state == "16"

    # Blind.
    assert (
        _state(hass, "cover.bedroom_bedroom_blind").attributes[ATTR_CURRENT_POSITION]
        == 40
    )

    # Read-only multisensor.
    assert _state(hass, "sensor.office_office_sensor_carbon_dioxide").state == "650"
    voc = _state(hass, "sensor.office_office_sensor_voc")
    assert voc.attributes["unit_of_measurement"] == "ppm"
    assert _state(hass, "sensor.office_office_sensor_last_motion").state.startswith(
        "2026-12-20T09:30:00"
    )
    assert _state(hass, "binary_sensor.office_office_sensor_power").state == STATE_ON
    assert hass.states.get(eid(hass, "switch.office_office_sensor")) is None

    # Hub.
    assert (
        _state(hass, "binary_sensor.utility_room_linkbox_connectivity").state
        == STATE_ON
    )
    assert (
        _state(hass, "sensor.utility_room_linkbox_water_guard_mode").state == "normal"
    )
    assert (
        _state(hass, "binary_sensor.utility_room_linkbox_water_guard_warning").state
        == STATE_OFF
    )

    # Home alarms live on the home device.
    water = _state(hass, "binary_sensor.test_home_water_alarm")
    assert water.state == STATE_ON
    assert water.attributes["device_class"] == "moisture"
    assert water.attributes["triggered_at"] == "2026-12-20T09:45:00.000Z"
    assert _state(hass, "binary_sensor.test_home_fire_alarm").state == STATE_OFF
    assert _state(hass, "switch.test_home_security_alarm_armed").state == STATE_OFF
    assert _state(hass, "button.test_home_resolve_water_alarm")


async def test_no_deprecation_warnings(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Home Assistant reports no deprecated API use by this integration."""
    await _setup(hass, config_entry)
    deprecations = [
        record.getMessage()
        for record in caplog.records
        if "abralife" in record.getMessage() and "deprecat" in record.getMessage()
    ]
    assert deprecations == []


async def test_device_registry(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """Devices hang off their hub, hubs off their home."""
    await _setup(hass, config_entry)
    registry = dr.async_get(hass)

    def _device(identifier: str) -> dr.DeviceEntry:
        if hasattr(registry, "async_get_devices"):  # Home Assistant 2026
            (device,) = registry.async_get_devices(identifiers={(DOMAIN, identifier)})
            return device
        device = registry.async_get_device(identifiers={(DOMAIN, identifier)})
        assert device is not None
        return device

    home = _device("home_home-1")
    hub = _device("hub_hub-1")
    valve = _device("device_dev-valve")
    assert hub.via_device_id == home.id
    assert valve.via_device_id == hub.id
    assert valve.serial_number == "WG-82104"
    assert valve.sw_version == "2.9.1"
    assert hub.connections == {(dr.CONNECTION_NETWORK_MAC, "aa:bb:cc:dd:ee:01")}


async def test_control_disabled_by_default(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """Commands are refused until control is turned on in options."""
    await _setup(hass, config_entry)
    with pytest.raises(ServiceValidationError) as err:
        await hass.services.async_call(
            "valve",
            SERVICE_OPEN_VALVE,
            {ATTR_ENTITY_ID: eid(hass, "valve.utility_room_main_water_valve")},
            blocking=True,
        )
    assert err.value.translation_key == "control_disabled"
    mock_client.set_open_percent.assert_not_called()
    assert _state(hass, "valve.utility_room_main_water_valve").state == "open"


async def test_valve_and_lock_commands(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """Valves (percent and unlocked styles) and locks send the right command."""
    await _setup(hass, control_entry)

    # Percent valve: close is 0 %, open is 100 %.
    await hass.services.async_call(
        "valve",
        SERVICE_CLOSE_VALVE,
        {ATTR_ENTITY_ID: eid(hass, "valve.utility_room_main_water_valve")},
        blocking=True,
    )
    mock_client.set_open_percent.assert_awaited_with("dev-valve", 0)
    assert _state(hass, "valve.utility_room_main_water_valve").state == "closed"
    await hass.services.async_call(
        "valve",
        SERVICE_OPEN_VALVE,
        {ATTR_ENTITY_ID: eid(hass, "valve.utility_room_main_water_valve")},
        blocking=True,
    )
    mock_client.set_open_percent.assert_awaited_with("dev-valve", 100)
    assert _state(hass, "valve.utility_room_main_water_valve").state == "open"
    mock_client.set_unlocked.assert_not_called()

    # Unlocked-style valve (Abra's SDK model).
    await hass.services.async_call(
        "valve",
        SERVICE_OPEN_VALVE,
        {ATTR_ENTITY_ID: eid(hass, "valve.utility_room_old_water_valve")},
        blocking=True,
    )
    mock_client.set_unlocked.assert_awaited_with("dev-valve2", True)
    assert _state(hass, "valve.utility_room_old_water_valve").state == "open"

    await hass.services.async_call(
        "lock",
        SERVICE_UNLOCK,
        {ATTR_ENTITY_ID: eid(hass, "lock.entrance_front_door")},
        blocking=True,
    )
    mock_client.set_unlocked.assert_awaited_with("dev-lock", True)
    assert _state(hass, "lock.entrance_front_door").state == "unlocked"


async def test_light_commands(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """Turning on a light with brightness and colour."""
    await _setup(hass, control_entry)

    await hass.services.async_call(
        "light",
        SERVICE_TURN_ON,
        {
            ATTR_ENTITY_ID: eid(hass, "light.living_room_living_room_lamp"),
            ATTR_BRIGHTNESS: 128,
            ATTR_HS_COLOR: (200, 50),
        },
        blocking=True,
    )
    mock_client.set_on.assert_awaited_with("dev-color", True)
    mock_client.set_brightness.assert_awaited_with("dev-color", 50)
    mock_client.set_color.assert_awaited_with("dev-color", 200, 50)
    state = _state(hass, "light.living_room_living_room_lamp")
    assert state.state == STATE_ON
    assert state.attributes[ATTR_BRIGHTNESS] == 128

    await hass.services.async_call(
        "light",
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: eid(hass, "light.entrance_entrance_lighting")},
        blocking=True,
    )
    mock_client.set_on.assert_awaited_with("dev-light", False)


async def test_climate_sets_delta(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """An absolute target becomes a delta from the current setpoint."""
    await _setup(hass, control_entry)
    await hass.services.async_call(
        "climate",
        SERVICE_SET_TEMPERATURE,
        {
            ATTR_ENTITY_ID: eid(hass, "climate.bathroom_bathroom_heating"),
            ATTR_TEMPERATURE: 21,
        },
        blocking=True,
    )
    mock_client.adjust_setpoint.assert_awaited_once_with("dev-thermostat", -2.0)
    assert (
        _state(hass, "climate.bathroom_bathroom_heating").attributes[ATTR_TEMPERATURE]
        == 21
    )


async def test_ev_and_alarm_commands(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """EV charging, charging current, alarm arm and resolve."""
    await _setup(hass, control_entry)

    await hass.services.async_call(
        "switch",
        SERVICE_TURN_OFF,
        {ATTR_ENTITY_ID: eid(hass, "switch.garage_garage_charger_charging")},
        blocking=True,
    )
    mock_client.set_ev_charging.assert_awaited_with("dev-ev", False)

    await hass.services.async_call(
        "number",
        "set_value",
        {
            ATTR_ENTITY_ID: eid(hass, "number.garage_garage_charger_charging_current"),
            "value": 10,
        },
        blocking=True,
    )
    mock_client.set_ev_charging_speed.assert_awaited_with("dev-ev", 10)

    await hass.services.async_call(
        "switch",
        SERVICE_TURN_ON,
        {ATTR_ENTITY_ID: eid(hass, "switch.test_home_security_alarm_armed")},
        blocking=True,
    )
    mock_client.set_alarm_armed.assert_awaited_with("alarm-security-1", True)
    assert _state(hass, "switch.test_home_security_alarm_armed").state == STATE_ON

    await hass.services.async_call(
        "button",
        SERVICE_PRESS,
        {ATTR_ENTITY_ID: eid(hass, "button.test_home_resolve_water_alarm")},
        blocking=True,
    )
    mock_client.resolve_alarm.assert_awaited_with("alarm-water-1")


async def test_command_error_is_reported(
    hass: HomeAssistant, mock_client: MagicMock, control_entry: MockConfigEntry
) -> None:
    """A rejected command becomes a readable error, and state is unchanged."""
    await _setup(hass, control_entry)
    mock_client.set_on.side_effect = AbraCommandError("Trait update failed")
    with pytest.raises(HomeAssistantError, match="Trait update failed"):
        await hass.services.async_call(
            "switch",
            SERVICE_TURN_ON,
            {ATTR_ENTITY_ID: eid(hass, "switch.kitchen_coffee_machine")},
            blocking=True,
        )
    assert _state(hass, "switch.kitchen_coffee_machine").state == STATE_OFF


async def test_auth_failure_starts_reauth(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """A rejected refresh token asks the user to sign in again."""
    mock_client.get_homes.side_effect = AbraAuthError("revoked")
    await _setup_expect_failure(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress()
    assert [flow["context"]["source"] for flow in flows] == [SOURCE_REAUTH]


async def test_connection_failure_retries(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """Network trouble at startup retries later."""
    mock_client.get_homes.side_effect = AbraConnectionError("timeout")
    await _setup_expect_failure(hass, config_entry)
    assert config_entry.state is ConfigEntryState.SETUP_RETRY


async def test_alarm_errors_keep_devices(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """If alarms can't be read, devices still load."""
    mock_client.get_alarms.side_effect = AbraConnectionError("nope")
    await _setup(hass, config_entry)
    assert _state(hass, "valve.utility_room_main_water_valve")
    assert hass.states.get(eid(hass, "binary_sensor.test_home_water_alarm")) is None


async def test_refresh_token_rotation_saved(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """A rotated refresh token is written back without a reload."""
    await _setup(hass, config_entry)
    on_refresh = mock_client.client_cls.call_args.kwargs["on_refresh_token"]
    on_refresh("refresh-rotated")
    await hass.async_block_till_done()
    assert config_entry.data[CONF_REFRESH_TOKEN] == "refresh-rotated"
    assert config_entry.state is ConfigEntryState.LOADED
    assert mock_client.client_cls.call_count == 1  # not reloaded


async def test_options_change_reloads(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """Changing options reloads the entry with the new settings."""
    await _setup(hass, config_entry)
    hass.config_entries.async_update_entry(
        config_entry, options={CONF_SCAN_INTERVAL: 120, CONF_ALLOW_CONTROL: True}
    )
    await hass.async_block_till_done()
    assert mock_client.client_cls.call_count == 2
    coordinator = config_entry.runtime_data
    assert coordinator.allow_control is True
    assert coordinator.update_interval.total_seconds() == 120


async def test_new_device_is_added(
    hass: HomeAssistant,
    mock_client: MagicMock,
    config_entry: MockConfigEntry,
    homes: list[dict[str, Any]],
) -> None:
    """A device paired later shows up on the next poll."""
    await _setup(hass, config_entry)
    assert hass.states.get(eid(hass, "sensor.new_sensor_temperature")) is None

    homes[0]["hubs"][0]["devices"].append(
        {
            "id": "dev-new",
            "deviceType": "HUMIDITY_SENSOR",
            "name": "New sensor",
            "serialNumber": "N-1",
            "traits": [
                {
                    "traitType": "SENSOR",
                    "commands": [],
                    "attributes": [
                        {"__typename": "TraitAttributeTemperature", "temperature": 18}
                    ],
                }
            ],
        }
    )
    await config_entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert _state(hass, "sensor.new_sensor_temperature").state == "18"


async def test_diagnostics_redacts(
    hass: HomeAssistant, mock_client: MagicMock, config_entry: MockConfigEntry
) -> None:
    """Diagnostics hide tokens, e-mail and serial numbers."""
    await _setup(hass, config_entry)
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    text = str(diag)
    assert "refresh-1" not in text
    assert "user@example.com" not in text
    assert "WG-82104" not in text
    assert "AA:BB:CC:DD:EE:01" not in text
    assert diag["homes"][0]["hubs"][0]["devices"][0]["name"] == "Main water valve"


async def _setup_expect_failure(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

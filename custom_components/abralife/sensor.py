"""Sensors for Abra devices and hubs."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfElectricCurrent,
    UnitOfElectricPotential,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, AbraHubEntity, async_setup_dynamic_entities
from .models import (
    T_AIR_QUALITY,
    T_BATTERY_LEVEL,
    T_BATTERY_VOLTAGE,
    T_CO2,
    T_EV_CHARGER,
    T_EV_SPEED,
    T_HUMIDITY,
    T_IS_CONNECTED,
    T_MAINS_VOLTAGE,
    T_MOTION,
    T_OPEN_PERCENT,
    T_POWER,
    T_SETPOINT,
    T_TEMPERATURE,
    T_VALVES_CONNECTED,
    T_VOC,
    find_attribute,
    is_controllable,
    parse_timestamp,
)

try:  # Home Assistant 2026.x
    from homeassistant.const import UnitOfRatio

    PPM: str = UnitOfRatio.PARTS_PER_MILLION
except ImportError:  # older versions
    from homeassistant.const import CONCENTRATION_PARTS_PER_MILLION as PPM

PARALLEL_UPDATES = 0


def _voltage_unit(attr: dict[str, Any]) -> str:
    if attr.get("dataType") == "MILIVOLT":
        return UnitOfElectricPotential.MILLIVOLT
    return UnitOfElectricPotential.VOLT


@dataclass(frozen=True, kw_only=True)
class AbraSensorDescription(SensorEntityDescription):
    """Describes a sensor that reads one trait attribute."""

    typename: str
    value_fn: Callable[[dict[str, Any]], StateType | datetime]
    unit_fn: Callable[[dict[str, Any]], str | None] | None = None
    # Device class that depends on the data (decided once, at creation).
    device_class_fn: Callable[[dict[str, Any]], SensorDeviceClass | None] | None = None
    # Only create the sensor when this returns True for the device.
    create_fn: Callable[[dict[str, Any]], bool] = lambda device: True


# Known values of Abra's enums, lower-cased. Unknown values show as unknown.
EV_STATUS_OPTIONS = [
    "ev_not_connected",
    "ready_to_charge",
    "charging_on",
    "charging_off",
    "charging_suspended_externally",
    "charging",
]
WATER_GUARD_MODE_OPTIONS = [
    "normal",
    "no_valve",
    "overridden",
    "restored",
    "tamper_warning",
    "tampered",
]


def _enum(value: Any, options: list[str]) -> str | None:
    if value is None:
        return None
    text = str(value).lower()
    return text if text in options else None


def _num(key: str) -> Callable[[dict[str, Any]], StateType]:
    def _get(attr: dict[str, Any]) -> StateType:
        value = attr.get(key)
        if isinstance(value, bool):
            return None
        return value if isinstance(value, (int, float)) else None

    return _get


DEVICE_SENSORS: tuple[AbraSensorDescription, ...] = (
    AbraSensorDescription(
        key="temperature",
        typename=T_TEMPERATURE,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("temperature"),
    ),
    AbraSensorDescription(
        key="humidity",
        typename=T_HUMIDITY,
        device_class=SensorDeviceClass.HUMIDITY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("humidity"),
    ),
    AbraSensorDescription(
        key="co2",
        typename=T_CO2,
        device_class=SensorDeviceClass.CO2,
        native_unit_of_measurement=PPM,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("co2"),
    ),
    AbraSensorDescription(
        key="voc",
        translation_key="voc",
        typename=T_VOC,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("voc"),
        unit_fn=lambda attr: PPM if attr.get("dataType") == "PPM" else None,
        device_class_fn=lambda attr: (
            SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
            if attr.get("dataType") == "PPM"
            else None
        ),
    ),
    AbraSensorDescription(
        key="air_quality",
        translation_key="air_quality",
        typename=T_AIR_QUALITY,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("airQuality"),
        unit_fn=lambda attr: PERCENTAGE if attr.get("dataType") == "PERCENT" else None,
    ),
    AbraSensorDescription(
        key="battery",
        typename=T_BATTERY_LEVEL,
        device_class=SensorDeviceClass.BATTERY,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_num("currentPowerSourceLevel"),
    ),
    AbraSensorDescription(
        key="battery_voltage",
        translation_key="battery_voltage",
        typename=T_BATTERY_VOLTAGE,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_num("batteryVoltage"),
        unit_fn=_voltage_unit,
    ),
    AbraSensorDescription(
        key="mains_voltage",
        translation_key="mains_voltage",
        typename=T_MAINS_VOLTAGE,
        device_class=SensorDeviceClass.VOLTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=_num("mainsVoltage"),
        unit_fn=_voltage_unit,
    ),
    AbraSensorDescription(
        key="power",
        typename=T_POWER,
        device_class=SensorDeviceClass.POWER,
        native_unit_of_measurement=UnitOfPower.WATT,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("runningPowerConsumption"),
        create_fn=lambda device: (
            (find_attribute(device, T_POWER) or {}).get("dataType") != "KWH"
        ),
    ),
    AbraSensorDescription(
        key="energy",
        typename=T_POWER,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=_num("runningPowerConsumption"),
        create_fn=lambda device: (
            (find_attribute(device, T_POWER) or {}).get("dataType") == "KWH"
        ),
    ),
    AbraSensorDescription(
        key="last_motion",
        translation_key="last_motion",
        typename=T_MOTION,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda attr: parse_timestamp(attr.get("lastMotionDetectedAt")),
    ),
    AbraSensorDescription(
        key="last_seen",
        translation_key="last_seen",
        typename=T_IS_CONNECTED,
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda attr: parse_timestamp(attr.get("reportedAt")),
    ),
    AbraSensorDescription(
        key="valves_connected",
        translation_key="valves_connected",
        typename=T_VALVES_CONNECTED,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_num("waterValvesConnected"),
    ),
    # Read-only versions of values that are normally controllable.
    AbraSensorDescription(
        key="target_temperature",
        translation_key="target_temperature",
        typename=T_SETPOINT,
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("temperatureSetpoint"),
        create_fn=lambda device: not is_controllable(device, T_SETPOINT),
    ),
    AbraSensorDescription(
        key="position",
        translation_key="position",
        typename=T_OPEN_PERCENT,
        native_unit_of_measurement=PERCENTAGE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("openPercent"),
        create_fn=lambda device: not is_controllable(device, T_OPEN_PERCENT),
    ),
    # EV charger.
    AbraSensorDescription(
        key="ev_status",
        translation_key="ev_status",
        typename=T_EV_CHARGER,
        device_class=SensorDeviceClass.ENUM,
        options=EV_STATUS_OPTIONS,
        value_fn=lambda attr: _enum(attr.get("status"), EV_STATUS_OPTIONS),
    ),
    AbraSensorDescription(
        key="ev_session_energy",
        translation_key="ev_session_energy",
        typename=T_EV_CHARGER,
        device_class=SensorDeviceClass.ENERGY,
        native_unit_of_measurement=UnitOfEnergy.KILO_WATT_HOUR,
        state_class=SensorStateClass.TOTAL_INCREASING,
        value_fn=_num("kwhCharged"),
    ),
    AbraSensorDescription(
        key="ev_session_cost",
        translation_key="ev_session_cost",
        typename=T_EV_CHARGER,
        device_class=SensorDeviceClass.MONETARY,
        value_fn=lambda attr: (
            _num("chargingSessionCost")(attr) if attr.get("currency") else None
        ),
        unit_fn=lambda attr: attr.get("currency") or None,
    ),
    AbraSensorDescription(
        key="ev_session_started",
        translation_key="ev_session_started",
        typename=T_EV_CHARGER,
        device_class=SensorDeviceClass.TIMESTAMP,
        value_fn=lambda attr: parse_timestamp(attr.get("chargingStartedAt")),
    ),
    AbraSensorDescription(
        key="ev_current",
        translation_key="ev_current",
        typename=T_EV_SPEED,
        device_class=SensorDeviceClass.CURRENT,
        native_unit_of_measurement=UnitOfElectricCurrent.AMPERE,
        state_class=SensorStateClass.MEASUREMENT,
        value_fn=_num("evCurrentAmperage"),
        create_fn=lambda device: not is_controllable(device, T_EV_SPEED),
    ),
)


@dataclass(frozen=True, kw_only=True)
class AbraHubSensorDescription(SensorEntityDescription):
    """Describes a hub sensor."""

    value_fn: Callable[[dict[str, Any]], StateType | datetime]
    exists_fn: Callable[[dict[str, Any]], bool]


HUB_SENSORS: tuple[AbraHubSensorDescription, ...] = (
    AbraHubSensorDescription(
        key="water_guard_mode",
        translation_key="water_guard_mode",
        device_class=SensorDeviceClass.ENUM,
        options=WATER_GUARD_MODE_OPTIONS,
        value_fn=lambda hub: _enum(
            (hub.get("waterGuard") or {}).get("mode"), WATER_GUARD_MODE_OPTIONS
        ),
        exists_fn=lambda hub: bool((hub.get("waterGuard") or {}).get("mode")),
    ),
    AbraHubSensorDescription(
        key="last_seen",
        translation_key="last_seen",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda hub: parse_timestamp(
            (find_attribute(hub, T_IS_CONNECTED) or {}).get("reportedAt")
        ),
        exists_fn=lambda hub: find_attribute(hub, T_IS_CONNECTED) is not None,
    ),
)


def _build(coordinator: AbraCoordinator) -> Iterator[SensorEntity]:
    for device_id, record in coordinator.data.devices.items():
        for description in DEVICE_SENSORS:
            if find_attribute(
                record.data, description.typename
            ) is not None and description.create_fn(record.data):
                yield AbraSensor(coordinator, device_id, description)
    for hub_id, hub_record in coordinator.data.hubs.items():
        for hub_description in HUB_SENSORS:
            if hub_description.exists_fn(hub_record.data):
                yield AbraHubSensor(coordinator, hub_id, hub_description)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra sensors."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraSensor(AbraDeviceEntity, SensorEntity):
    """A sensor reading one device attribute."""

    entity_description: AbraSensorDescription

    def __init__(
        self,
        coordinator: AbraCoordinator,
        device_id: str,
        description: AbraSensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, device_id, description.key)
        self.entity_description = description
        if description.device_class_fn is not None:
            attr = self.attribute(description.typename) or {}
            self._attr_device_class = description.device_class_fn(attr)

    @property
    def native_value(self) -> StateType | datetime:
        """Current value."""
        attr = self.attribute(self.entity_description.typename)
        return self.entity_description.value_fn(attr) if attr else None

    @property
    def native_unit_of_measurement(self) -> str | None:
        """Unit, which for some attributes depends on the data."""
        if self.entity_description.unit_fn is not None:
            attr = self.attribute(self.entity_description.typename)
            return self.entity_description.unit_fn(attr) if attr else None
        return self.entity_description.native_unit_of_measurement


class AbraHubSensor(AbraHubEntity, SensorEntity):
    """A sensor on a hub."""

    entity_description: AbraHubSensorDescription

    def __init__(
        self,
        coordinator: AbraCoordinator,
        hub_id: str,
        description: AbraHubSensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, hub_id, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        """Current value."""
        return self.entity_description.value_fn(self.hub) if self.hub else None

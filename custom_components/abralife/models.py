"""Helpers for reading Abra homes, hubs and devices.

Abra describes every device as a list of *traits*. Each trait has a list of
typed *attributes* (``TraitAttributeTemperature``, ``TraitAttributeIsOn``...)
and a list of *commands* it accepts. These helpers hide that structure.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

T_IS_CONNECTED = "TraitAttributeIsConnected"
T_GATEWAY_CONNECTED = "TraitAttributeGatewayConnected"
T_BRIGHTNESS = "TraitAttributeBrightness"
T_COLOR = "TraitAttributeColor"
T_IS_ON = "TraitAttributeIsOn"
T_OPEN_PERCENT = "TraitAttributeOpenPercent"
T_BATTERY_LEVEL = "TraitAttributeCurrentPowerSourceLevel"
T_LOW_BATTERY = "TraitAttributeLowBatteryWarning"
T_BATTERY_VOLTAGE = "TraitAttributeBatteryVoltage"
T_MAINS_VOLTAGE = "TraitAttributeMainsVoltage"
T_POWER = "TraitAttributeRunningPowerConsumption"
T_HUMIDITY = "TraitAttributeHumidity"
T_TEMPERATURE = "TraitAttributeTemperature"
T_CO2 = "TraitAttributeCo2"
T_VOC = "TraitAttributeVoc"
T_AIR_QUALITY = "TraitAttributeAirQuality"
T_MOTION = "TraitAttributeMotionDetected"
T_IS_UNLOCKED = "TraitAttributeIsUnlocked"
T_FAULT = "TraitAttributeFault"
T_SETPOINT = "TraitAttributeTemperatureSetpoint"
T_HEATING_ACTIVE = "TraitAttributeHeatingElementActive"
T_ALARM = "TraitAttributeAlarm"
T_IS_ARMED = "TraitAttributeIsArmed"
T_VALVES_CONNECTED = "TraitAttributeWaterValvesConnected"
T_CABLE_CONNECTED = "TraitAttributeWaterDetectorCableConnected"
T_EV_CHARGER = "TraitAttributeElectricVehicleCharger"
T_EV_SPEED = "TraitAttributeEvChargingSpeed"
T_BASIC_INFO = "TraitAttributeBasicInfo"

# Attribute type -> command that changes it (from Abra's CommandType enum).
COMMAND_FOR_ATTRIBUTE = {
    T_IS_ON: "TURN_ON",
    T_BRIGHTNESS: "BRIGHTNESS",
    T_COLOR: "COLOR",
    T_OPEN_PERCENT: "OPEN_PERCENT",
    T_IS_UNLOCKED: "UNLOCK",
    T_SETPOINT: "TEMPERATURE_SETPOINT",
    T_EV_CHARGER: "EV_CHARGE",
    T_EV_SPEED: "EV_CHARGING_SPEED",
}

LIGHT_DEVICE_TYPES = {"LIGHT", "DIMMABLE_LIGHT", "COLOR_LIGHT"}
EV_CHARGING_STATES = {"CHARGING_ON", "CHARGING"}


@dataclass(slots=True)
class HubRecord:
    """A hub (gateway) and the home it belongs to."""

    home_id: str
    data: dict[str, Any]


@dataclass(slots=True)
class DeviceRecord:
    """A device, its home and the hub it is paired with."""

    home_id: str
    hub_id: str | None
    data: dict[str, Any]


@dataclass(slots=True)
class AlarmRecord:
    """A home-level alarm (water, fire, security...)."""

    home_id: str
    data: dict[str, Any]


@dataclass(slots=True)
class AbraData:
    """Everything one poll returns."""

    homes: dict[str, dict[str, Any]] = field(default_factory=dict)
    hubs: dict[str, HubRecord] = field(default_factory=dict)
    devices: dict[str, DeviceRecord] = field(default_factory=dict)
    alarms: dict[str, AlarmRecord] = field(default_factory=dict)

    @classmethod
    def from_api(
        cls,
        homes: list[dict[str, Any]],
        alarms: dict[str, list[dict[str, Any]]],
    ) -> AbraData:
        """Index the API response by id."""
        data = cls()
        for home in homes:
            home_id = home.get("id")
            if not home_id:
                continue
            data.homes[home_id] = home
            for hub in home.get("hubs") or []:
                if not hub or not hub.get("id"):
                    continue
                data.hubs[hub["id"]] = HubRecord(home_id, hub)
                for device in hub.get("devices") or []:
                    if device and device.get("id"):
                        data.devices[device["id"]] = DeviceRecord(
                            home_id, hub["id"], device
                        )
        for home_id, home_alarms in alarms.items():
            for alarm in home_alarms:
                if alarm and alarm.get("id"):
                    data.alarms[alarm["id"]] = AlarmRecord(home_id, alarm)
        return data

    def shape(self) -> frozenset[tuple[str, ...]]:
        """What exists, ignoring values: ids and the attribute types they report.

        Entities only need to be (re)built when this changes.
        """
        items: set[tuple[str, ...]] = {("home", home_id) for home_id in self.homes}
        for kind, records in (("hub", self.hubs), ("device", self.devices)):
            for obj_id, record in records.items():
                items.add((kind, obj_id))
                if kind == "hub":
                    guard = record.data.get("waterGuard")
                    if guard:
                        items.add(("hub", obj_id, "waterGuard"))
                    if (guard or {}).get("mode"):
                        items.add(("hub", obj_id, "waterGuardMode"))
                for trait in iter_traits(record.data):
                    for attr in trait.get("attributes") or []:
                        if attr and attr.get("__typename"):
                            items.add((kind, obj_id, attr["__typename"]))
        for alarm_id, alarm in self.alarms.items():
            items.add(("alarm", alarm_id, str("isArmed" in alarm.data)))
        return frozenset(items)


def iter_traits(obj: dict[str, Any] | None) -> Iterator[dict[str, Any]]:
    """Yield the traits of a hub or device."""
    for trait in (obj or {}).get("traits") or []:
        if trait:
            yield trait


def find_attribute(obj: dict[str, Any] | None, typename: str) -> dict[str, Any] | None:
    """Return the first attribute of a type, or None."""
    for trait in iter_traits(obj):
        for attr in trait.get("attributes") or []:
            if attr and attr.get("__typename") == typename:
                return attr
    return None


def is_controllable(obj: dict[str, Any] | None, typename: str) -> bool:
    """True if the attribute exists and Abra says it can be changed.

    An attribute counts as controllable if it is marked ``editable`` or its
    trait lists the matching command.
    """
    command = COMMAND_FOR_ATTRIBUTE.get(typename)
    for trait in iter_traits(obj):
        for attr in trait.get("attributes") or []:
            if attr and attr.get("__typename") == typename:
                if attr.get("editable"):
                    return True
                return command is not None and command in (trait.get("commands") or [])
    return False


def device_type(device: dict[str, Any] | None) -> str:
    """Upper-case device type, or an empty string."""
    return str((device or {}).get("deviceType") or "").upper()


def is_valve(device: dict[str, Any]) -> bool:
    """True for water shut-off valves.

    Valves report open/closed either as ``OpenPercent`` (100 = open, seen on
    real water guard valves) or as ``IsUnlocked`` (how Abra's SDK models them;
    the SDK treats any WATER device with that attribute as a valve).
    """
    kind = device_type(device)
    return "VALVE" in kind or (
        "WATER" in kind and find_attribute(device, T_IS_UNLOCKED) is not None
    )


def is_light(device: dict[str, Any]) -> bool:
    """True for lights, by type or because brightness can be set."""
    return device_type(device) in LIGHT_DEVICE_TYPES or is_controllable(
        device, T_BRIGHTNESS
    )


def is_climate(device: dict[str, Any]) -> bool:
    """True if the device has a settable temperature setpoint."""
    return is_controllable(device, T_SETPOINT)


def as_bool(value: Any) -> bool | None:
    """A boolean, or None when Abra didn't report the value."""
    return None if value is None else bool(value)


def alarm_is_active(value: Any) -> bool:
    """Interpret ``TraitAttributeAlarm.alarm`` (an AlarmType enum)."""
    return value not in (None, False, "", "NO_ALARM")


def parse_timestamp(value: Any) -> datetime | None:
    """Parse an ISO 8601 string from Abra into an aware datetime."""
    if not value or not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def pretty(value: str | None) -> str:
    """``DIMMABLE_LIGHT`` -> ``Dimmable light``."""
    if not value:
        return ""
    text = str(value).replace("_", " ").strip().lower()
    return text[:1].upper() + text[1:]

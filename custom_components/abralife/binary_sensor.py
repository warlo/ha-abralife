"""Binary sensors for Abra devices, hubs and home alarms."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
    BinarySensorEntityDescription,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import (
    AbraAlarmEntity,
    AbraDeviceEntity,
    AbraHubEntity,
    async_setup_dynamic_entities,
)
from .models import (
    T_ALARM,
    T_CABLE_CONNECTED,
    T_FAULT,
    T_HEATING_ACTIVE,
    T_IS_ARMED,
    T_IS_CONNECTED,
    T_IS_ON,
    T_IS_UNLOCKED,
    T_LOW_BATTERY,
    alarm_is_active,
    as_bool,
    device_type,
    find_attribute,
    is_climate,
    is_controllable,
    is_light,
    is_valve,
)

PARALLEL_UPDATES = 0


def _device_alarm_class(device: dict[str, Any]) -> BinarySensorDeviceClass:
    # Based on the device type only, so it is the same after every restart.
    kind = device_type(device)
    if "SMOKE" in kind or "FIRE" in kind:
        return BinarySensorDeviceClass.SMOKE
    if "WATER" in kind:
        return BinarySensorDeviceClass.MOISTURE
    if "MOTION" in kind:
        return BinarySensorDeviceClass.MOTION
    return BinarySensorDeviceClass.SAFETY


@dataclass(frozen=True, kw_only=True)
class AbraBinarySensorDescription(BinarySensorEntityDescription):
    """Describes a binary sensor that reads one trait attribute."""

    typename: str
    is_on_fn: Callable[[dict[str, Any]], bool | None]
    create_fn: Callable[[dict[str, Any]], bool] = lambda device: True
    device_class_fn: (
        Callable[[dict[str, Any]], BinarySensorDeviceClass | None] | None
    ) = None
    attributes_fn: Callable[[dict[str, Any]], dict[str, Any]] | None = None


def _bool(key: str) -> Callable[[dict[str, Any]], bool | None]:
    def _get(attr: dict[str, Any]) -> bool | None:
        value = attr.get(key)
        return None if value is None else bool(value)

    return _get


DEVICE_BINARY_SENSORS: tuple[AbraBinarySensorDescription, ...] = (
    AbraBinarySensorDescription(
        key="connectivity",
        typename=T_IS_CONNECTED,
        device_class=BinarySensorDeviceClass.CONNECTIVITY,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=_bool("isConnected"),
    ),
    AbraBinarySensorDescription(
        key="low_battery",
        typename=T_LOW_BATTERY,
        device_class=BinarySensorDeviceClass.BATTERY,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=_bool("lowBatteryWarning"),
    ),
    AbraBinarySensorDescription(
        key="fault",
        translation_key="fault",
        typename=T_FAULT,
        device_class=BinarySensorDeviceClass.PROBLEM,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=lambda attr: any(attr.get("fault") or ()),
        attributes_fn=lambda attr: {
            "faults": [
                {
                    "code": fault.get("code"),
                    "name": fault.get("name"),
                    "description": fault.get("description"),
                }
                for fault in attr.get("fault") or []
                if fault
            ]
        },
    ),
    AbraBinarySensorDescription(
        key="alarm",
        translation_key="device_alarm",
        typename=T_ALARM,
        is_on_fn=lambda attr: alarm_is_active(attr.get("alarm")),
        device_class_fn=_device_alarm_class,
        attributes_fn=lambda attr: {
            "alarm_type": attr.get("alarm"),
            "snoozed": attr.get("snoozed"),
        },
    ),
    AbraBinarySensorDescription(
        key="heating",
        typename=T_HEATING_ACTIVE,
        device_class=BinarySensorDeviceClass.HEAT,
        is_on_fn=_bool("heatingElementActive"),
    ),
    AbraBinarySensorDescription(
        key="armed",
        translation_key="armed",
        typename=T_IS_ARMED,
        is_on_fn=_bool("isArmed"),
    ),
    AbraBinarySensorDescription(
        key="sensor_cable",
        translation_key="sensor_cable",
        typename=T_CABLE_CONNECTED,
        device_class=BinarySensorDeviceClass.PLUG,
        entity_category=EntityCategory.DIAGNOSTIC,
        is_on_fn=_bool("waterDetectorCableConnected"),
    ),
    # Read-only versions of values that are normally controllable.
    AbraBinarySensorDescription(
        key="power_state",
        typename=T_IS_ON,
        device_class=BinarySensorDeviceClass.POWER,
        is_on_fn=_bool("isOn"),
        create_fn=lambda device: (
            not is_controllable(device, T_IS_ON)
            and not is_light(device)
            and not is_climate(device)
        ),
    ),
    AbraBinarySensorDescription(
        key="valve_open",
        translation_key="valve_open",
        typename=T_IS_UNLOCKED,
        device_class=BinarySensorDeviceClass.OPENING,
        is_on_fn=_bool("isUnlocked"),
        create_fn=lambda device: (
            is_valve(device) and not is_controllable(device, T_IS_UNLOCKED)
        ),
    ),
    AbraBinarySensorDescription(
        key="unlocked",
        typename=T_IS_UNLOCKED,
        device_class=BinarySensorDeviceClass.LOCK,
        is_on_fn=_bool("isUnlocked"),
        create_fn=lambda device: (
            not is_valve(device) and not is_controllable(device, T_IS_UNLOCKED)
        ),
    ),
)

ALARM_DEVICE_CLASSES = {
    "WaterAlarm": BinarySensorDeviceClass.MOISTURE,
    "FireAlarm": BinarySensorDeviceClass.SMOKE,
}


def _build(coordinator: AbraCoordinator) -> Iterator[BinarySensorEntity]:
    data = coordinator.data
    for device_id, record in data.devices.items():
        for description in DEVICE_BINARY_SENSORS:
            if find_attribute(
                record.data, description.typename
            ) is not None and description.create_fn(record.data):
                yield AbraDeviceBinarySensor(coordinator, device_id, description)
    for hub_id, hub_record in data.hubs.items():
        if find_attribute(hub_record.data, T_IS_CONNECTED) is not None:
            yield AbraHubConnectivity(coordinator, hub_id)
        if hub_record.data.get("waterGuard"):
            yield AbraHubWaterGuardWarning(coordinator, hub_id)
    for alarm_id in data.alarms:
        yield AbraHomeAlarm(coordinator, alarm_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra binary sensors."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraDeviceBinarySensor(AbraDeviceEntity, BinarySensorEntity):
    """A binary sensor reading one device attribute."""

    entity_description: AbraBinarySensorDescription

    def __init__(
        self,
        coordinator: AbraCoordinator,
        device_id: str,
        description: AbraBinarySensorDescription,
    ) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, device_id, description.key)
        self.entity_description = description
        if description.device_class_fn is not None:
            self._attr_device_class = description.device_class_fn(
                coordinator.data.devices[device_id].data
            )

    @property
    def is_on(self) -> bool | None:
        """Current state."""
        attr = self.attribute(self.entity_description.typename)
        return self.entity_description.is_on_fn(attr) if attr else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        """Extra details, such as fault codes."""
        if self.entity_description.attributes_fn is None:
            return None
        attr = self.attribute(self.entity_description.typename)
        return self.entity_description.attributes_fn(attr) if attr else None


class AbraHubConnectivity(AbraHubEntity, BinarySensorEntity):
    """Whether the hub is connected to the Abra cloud."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator: AbraCoordinator, hub_id: str) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, hub_id, "connectivity")

    @property
    def is_on(self) -> bool | None:
        """Connected?"""
        attr = find_attribute(self.hub, T_IS_CONNECTED)
        return as_bool((attr or {}).get("isConnected"))


class AbraHubWaterGuardWarning(AbraHubEntity, BinarySensorEntity):
    """On when the hub's water guard shows a warning."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_translation_key = "water_guard_warning"

    def __init__(self, coordinator: AbraCoordinator, hub_id: str) -> None:
        """Set up the sensor."""
        super().__init__(coordinator, hub_id, "water_guard_warning")

    @property
    def is_on(self) -> bool | None:
        """Warning level 1 or 2 active?"""
        guard = (self.hub or {}).get("waterGuard")
        if guard is None:
            return None
        return bool(guard.get("showLevel1Warning") or guard.get("showLevel2Warning"))

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Water guard details."""
        guard = (self.hub or {}).get("waterGuard") or {}
        return {
            "mode": guard.get("mode"),
            "level_1_warning": guard.get("showLevel1Warning"),
            "level_2_warning": guard.get("showLevel2Warning"),
            "tamper_mode_triggers_at": guard.get("tamperModeTriggersAt"),
            "override_mode_triggered_at": guard.get("overrideModeTriggeredAt"),
        }


class AbraHomeAlarm(AbraAlarmEntity, BinarySensorEntity):
    """A home alarm. On while Abra reports it as ALARM."""

    def __init__(self, coordinator: AbraCoordinator, alarm_id: str) -> None:
        """Set up the alarm sensor."""
        super().__init__(coordinator, alarm_id, "state")
        typename = str(coordinator.data.alarms[alarm_id].data.get("__typename"))
        self._attr_device_class = ALARM_DEVICE_CLASSES.get(
            typename, BinarySensorDeviceClass.SAFETY
        )

    @property
    def is_on(self) -> bool | None:
        """True while the alarm is going off."""
        state = (self.alarm or {}).get("state")
        return None if state is None else state == "ALARM"

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        """Alarm details."""
        alarm = self.alarm or {}
        attrs = {
            "alarm_state": str(alarm.get("state") or "").lower() or None,
            "triggered_at": alarm.get("triggeredAt"),
            "snooze_expires_at": alarm.get("snoozeExpiresAt"),
        }
        if "isArmed" in alarm:
            attrs["armed"] = alarm.get("isArmed")
        return attrs

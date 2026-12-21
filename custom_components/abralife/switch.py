"""Switches: plugs and relays, EV charging, and arming security alarms."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraAlarmEntity, AbraDeviceEntity, async_setup_dynamic_entities
from .models import (
    EV_CHARGING_STATES,
    T_EV_CHARGER,
    T_IS_ON,
    as_bool,
    device_type,
    is_climate,
    is_controllable,
    is_light,
)

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[SwitchEntity]:
    data = coordinator.data
    for device_id, record in data.devices.items():
        device = record.data
        if (
            is_controllable(device, T_IS_ON)
            and not is_light(device)
            and not is_climate(device)
        ):
            yield AbraPowerSwitch(coordinator, device_id)
        if is_controllable(device, T_EV_CHARGER):
            yield AbraEvChargingSwitch(coordinator, device_id)
    for alarm_id, alarm in data.alarms.items():
        if "isArmed" in alarm.data:
            yield AbraAlarmArmSwitch(coordinator, alarm_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra switches."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraPowerSwitch(AbraDeviceEntity, SwitchEntity):
    """Turn a plug, relay or other on/off device on and off."""

    _attr_name = None

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the switch."""
        super().__init__(coordinator, device_id, "power")
        kind = device_type(coordinator.data.devices[device_id].data)
        self._attr_device_class = (
            SwitchDeviceClass.OUTLET if "PLUG" in kind else SwitchDeviceClass.SWITCH
        )

    @property
    def is_on(self) -> bool | None:
        """On?"""
        attr = self.attribute(T_IS_ON)
        return as_bool((attr or {}).get("isOn"))

    async def _set(self, on: bool) -> None:
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_on(self.device_id, on),
            device_id=self.device_id,
            typename=T_IS_ON,
            optimistic={"isOn": on},
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        await self._set(False)


class AbraEvChargingSwitch(AbraDeviceEntity, SwitchEntity):
    """Start and stop EV charging."""

    _attr_translation_key = "ev_charging"

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the switch."""
        super().__init__(coordinator, device_id, "ev_charging")

    @property
    def is_on(self) -> bool | None:
        """Charging?"""
        attr = self.attribute(T_EV_CHARGER)
        if attr is None or attr.get("status") is None:
            return None
        return str(attr["status"]).upper() in EV_CHARGING_STATES

    async def _set(self, on: bool) -> None:
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_ev_charging(self.device_id, on),
            device_id=self.device_id,
            typename=T_EV_CHARGER,
            optimistic={"status": "CHARGING_ON" if on else "CHARGING_OFF"},
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Start charging."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Stop charging."""
        await self._set(False)


class AbraAlarmArmSwitch(AbraAlarmEntity, SwitchEntity):
    """Arm or disarm a security alarm."""

    def __init__(self, coordinator: AbraCoordinator, alarm_id: str) -> None:
        """Set up the switch."""
        super().__init__(coordinator, alarm_id, "armed")
        self._attr_translation_key = f"{self._attr_translation_key}_armed"

    @property
    def is_on(self) -> bool | None:
        """Armed?"""
        value = (self.alarm or {}).get("isArmed")
        return None if value is None else bool(value)

    async def _set(self, armed: bool) -> None:
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_alarm_armed(self.alarm_id, armed),
            alarm_id=self.alarm_id,
            optimistic={"isArmed": armed},
        )

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Arm."""
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Disarm."""
        await self._set(False)

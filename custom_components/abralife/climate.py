"""Thermostats and heaters with a temperature setpoint."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.climate import (
    ATTR_HVAC_MODE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DOMAIN
from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, async_setup_dynamic_entities
from .models import (
    T_HEATING_ACTIVE,
    T_IS_ON,
    T_SETPOINT,
    T_TEMPERATURE,
    device_type,
    is_climate,
    is_controllable,
)

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[ClimateEntity]:
    for device_id, record in coordinator.data.devices.items():
        if is_climate(record.data):
            yield AbraClimate(coordinator, device_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra thermostats."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraClimate(AbraDeviceEntity, ClimateEntity):
    """A thermostat.

    Abra's API changes the setpoint by a delta, so setting an absolute target
    sends ``target - current setpoint``.
    """

    _attr_name = None
    _attr_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the thermostat."""
        super().__init__(coordinator, device_id, "climate")
        device = coordinator.data.devices[device_id].data
        self._active_mode = (
            HVACMode.COOL if "COOL" in device_type(device) else HVACMode.HEAT
        )
        self._has_on_off = is_controllable(device, T_IS_ON)
        features = ClimateEntityFeature.TARGET_TEMPERATURE
        modes = [self._active_mode]
        if self._has_on_off:
            features |= ClimateEntityFeature.TURN_ON | ClimateEntityFeature.TURN_OFF
            modes.append(HVACMode.OFF)
        self._attr_supported_features = features
        self._attr_hvac_modes = modes

    @property
    def _setpoint(self) -> dict[str, Any]:
        return self.attribute(T_SETPOINT) or {}

    @property
    def current_temperature(self) -> float | None:
        """Measured temperature."""
        return (self.attribute(T_TEMPERATURE) or {}).get("temperature")

    @property
    def target_temperature(self) -> float | None:
        """Setpoint."""
        return self._setpoint.get("temperatureSetpoint")

    @property
    def min_temp(self) -> float:
        """Lowest allowed setpoint."""
        value = self._setpoint.get("minSetpoint")
        return float(value) if value is not None else 5.0

    @property
    def max_temp(self) -> float:
        """Highest allowed setpoint."""
        value = self._setpoint.get("maxSetpoint")
        return float(value) if value is not None else 35.0

    @property
    def hvac_mode(self) -> HVACMode | None:
        """Heat (or cool), or off (only when off can be chosen)."""
        attr = self.attribute(T_IS_ON)
        if self._has_on_off and attr is not None and attr.get("isOn") is False:
            return HVACMode.OFF
        return self._active_mode

    @property
    def hvac_action(self) -> HVACAction | None:
        """Heating right now?"""
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        attr = self.attribute(T_HEATING_ACTIVE)
        if attr is None or attr.get("heatingElementActive") is None:
            return None
        return HVACAction.HEATING if attr["heatingElementActive"] else HVACAction.IDLE

    async def async_set_temperature(self, **kwargs: Any) -> None:
        """Set a new target temperature, and the mode if one is given."""
        if (hvac_mode := kwargs.get(ATTR_HVAC_MODE)) is not None:
            await self.async_set_hvac_mode(hvac_mode)
        if (target := kwargs.get(ATTR_TEMPERATURE)) is None:
            return
        # The setpoint shown includes commands the device hasn't confirmed
        # yet, so repeating a target never sends the same change twice.
        current = self.target_temperature
        if current is None:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="setpoint_unknown"
            )
        delta = round(float(target) - float(current), 2)
        if delta == 0:
            return
        await self.coordinator.async_command(
            lambda: self.coordinator.client.adjust_setpoint(self.device_id, delta),
            device_id=self.device_id,
            typename=T_SETPOINT,
            optimistic={"temperatureSetpoint": float(target)},
        )

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        """Turn on or off."""
        if hvac_mode not in self.hvac_modes:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="hvac_mode_not_supported",
                translation_placeholders={"mode": str(hvac_mode)},
            )
        if not self._has_on_off:
            return
        on = hvac_mode != HVACMode.OFF
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_on(self.device_id, on),
            device_id=self.device_id,
            typename=T_IS_ON,
            optimistic={"isOn": on},
        )

    async def async_turn_on(self) -> None:
        """Turn on."""
        await self.async_set_hvac_mode(self._active_mode)

    async def async_turn_off(self) -> None:
        """Turn off."""
        await self.async_set_hvac_mode(HVACMode.OFF)

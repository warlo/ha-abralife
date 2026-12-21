"""EV charging current."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.number import (
    NumberDeviceClass,
    NumberEntity,
    NumberMode,
)
from homeassistant.const import UnitOfElectricCurrent
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, async_setup_dynamic_entities
from .models import T_EV_SPEED, is_controllable

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[NumberEntity]:
    for device_id, record in coordinator.data.devices.items():
        if is_controllable(record.data, T_EV_SPEED):
            yield AbraEvChargingCurrent(coordinator, device_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra numbers."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraEvChargingCurrent(AbraDeviceEntity, NumberEntity):
    """Charging current limit in amperes."""

    _attr_translation_key = "ev_charging_current"
    _attr_device_class = NumberDeviceClass.CURRENT
    _attr_native_unit_of_measurement = UnitOfElectricCurrent.AMPERE
    _attr_native_step = 1
    _attr_mode = NumberMode.SLIDER

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the number."""
        super().__init__(coordinator, device_id, "ev_charging_current")

    @property
    def native_value(self) -> float | None:
        """Current setting."""
        return (self.attribute(T_EV_SPEED) or {}).get("evCurrentAmperage")

    @property
    def native_min_value(self) -> float:
        """Lowest allowed current."""
        value = (self.attribute(T_EV_SPEED) or {}).get("evMinAmperage")
        return float(value) if value is not None else 6.0

    @property
    def native_max_value(self) -> float:
        """Highest allowed current."""
        value = (self.attribute(T_EV_SPEED) or {}).get("evMaxAmperage")
        return float(value) if value is not None else 32.0

    async def async_set_native_value(self, value: float) -> None:
        """Change the charging current."""
        amperage = round(value)
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_ev_charging_speed(
                self.device_id, amperage
            ),
            device_id=self.device_id,
            typename=T_EV_SPEED,
            optimistic={"evCurrentAmperage": amperage},
        )

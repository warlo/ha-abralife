"""Water shut-off valves."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.valve import (
    ValveDeviceClass,
    ValveEntity,
    ValveEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, async_setup_dynamic_entities
from .models import (
    T_IS_UNLOCKED,
    T_OPEN_PERCENT,
    as_bool,
    is_controllable,
    is_valve,
)

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[ValveEntity]:
    for device_id, record in coordinator.data.devices.items():
        device = record.data
        if is_valve(device) and (
            is_controllable(device, T_OPEN_PERCENT)
            or is_controllable(device, T_IS_UNLOCKED)
        ):
            yield AbraWaterValve(coordinator, device_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra valves."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraWaterValve(AbraDeviceEntity, ValveEntity):
    """A water shut-off valve.

    Abra valves report their state in one of two ways:

    * ``OpenPercent``: 100 is open, 0 is closed (water guard valves).
    * ``IsUnlocked``: unlocked is open (how Abra's SDK models valves).
    """

    _attr_name = None
    _attr_device_class = ValveDeviceClass.WATER
    _attr_supported_features = ValveEntityFeature.OPEN | ValveEntityFeature.CLOSE

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the valve."""
        super().__init__(coordinator, device_id, "valve")
        device = coordinator.data.devices[device_id].data
        self._uses_percent = is_controllable(device, T_OPEN_PERCENT)
        self._attr_reports_position = self._uses_percent

    @property
    def current_valve_position(self) -> int | None:
        """Open percentage, for valves that report one."""
        if not self._uses_percent:
            return None
        attr = self.attribute(T_OPEN_PERCENT)
        if attr is None or attr.get("openPercent") is None:
            return None
        return round(attr["openPercent"])

    @property
    def is_closed(self) -> bool | None:
        """Closed?"""
        if self._uses_percent:
            position = self.current_valve_position
            return None if position is None else position == 0
        attr = self.attribute(T_IS_UNLOCKED)
        unlocked = as_bool((attr or {}).get("isUnlocked"))
        return None if unlocked is None else not unlocked

    async def _set(self, open_: bool) -> None:
        client = self.coordinator.client
        if self._uses_percent:
            percent = 100 if open_ else 0
            await self.coordinator.async_command(
                lambda: client.set_open_percent(self.device_id, percent),
                device_id=self.device_id,
                typename=T_OPEN_PERCENT,
                optimistic={"openPercent": float(percent)},
            )
            return
        await self.coordinator.async_command(
            lambda: client.set_unlocked(self.device_id, open_),
            device_id=self.device_id,
            typename=T_IS_UNLOCKED,
            optimistic={"isUnlocked": open_},
        )

    async def async_open_valve(self) -> None:
        """Open the water."""
        await self._set(True)

    async def async_close_valve(self) -> None:
        """Shut off the water."""
        await self._set(False)

"""Blinds and other devices with an open percentage."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.cover import (
    ATTR_POSITION,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, async_setup_dynamic_entities
from .models import T_OPEN_PERCENT, is_controllable, is_valve

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[CoverEntity]:
    for device_id, record in coordinator.data.devices.items():
        # Water valves also report an open percentage; they get a valve entity.
        if is_controllable(record.data, T_OPEN_PERCENT) and not is_valve(record.data):
            yield AbraCover(coordinator, device_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra covers."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraCover(AbraDeviceEntity, CoverEntity):
    """A cover with a position from 0 (closed) to 100 (open)."""

    _attr_name = None
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.SET_POSITION
    )

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the cover."""
        super().__init__(coordinator, device_id, "cover")

    @property
    def current_cover_position(self) -> int | None:
        """Position 0-100."""
        attr = self.attribute(T_OPEN_PERCENT)
        if attr is None or attr.get("openPercent") is None:
            return None
        return round(attr["openPercent"])

    @property
    def is_closed(self) -> bool | None:
        """Fully closed?"""
        position = self.current_cover_position
        return None if position is None else position == 0

    async def _set(self, position: int) -> None:
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_open_percent(self.device_id, position),
            device_id=self.device_id,
            typename=T_OPEN_PERCENT,
            optimistic={"openPercent": position},
        )

    async def async_open_cover(self, **kwargs: Any) -> None:
        """Open fully."""
        await self._set(100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        """Close fully."""
        await self._set(0)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        """Move to a position."""
        await self._set(int(kwargs[ATTR_POSITION]))

"""Door locks."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.lock import LockEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, async_setup_dynamic_entities
from .models import T_IS_UNLOCKED, as_bool, is_controllable, is_valve

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[LockEntity]:
    for device_id, record in coordinator.data.devices.items():
        if not is_valve(record.data) and is_controllable(record.data, T_IS_UNLOCKED):
            yield AbraLock(coordinator, device_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra locks."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraLock(AbraDeviceEntity, LockEntity):
    """A smart lock."""

    _attr_name = None

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the lock."""
        super().__init__(coordinator, device_id, "lock")

    @property
    def is_locked(self) -> bool | None:
        """Locked?"""
        attr = self.attribute(T_IS_UNLOCKED)
        unlocked = as_bool((attr or {}).get("isUnlocked"))
        return None if unlocked is None else not unlocked

    async def _set(self, unlocked: bool) -> None:
        await self.coordinator.async_command(
            lambda: self.coordinator.client.set_unlocked(self.device_id, unlocked),
            device_id=self.device_id,
            typename=T_IS_UNLOCKED,
            optimistic={"isUnlocked": unlocked},
        )

    async def async_lock(self, **kwargs: Any) -> None:
        """Lock."""
        await self._set(False)

    async def async_unlock(self, **kwargs: Any) -> None:
        """Unlock."""
        await self._set(True)

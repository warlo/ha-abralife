"""Buttons to resolve (silence) home alarms."""

from __future__ import annotations

from collections.abc import Iterator

from homeassistant.components.button import ButtonEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraAlarmEntity, async_setup_dynamic_entities

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[ButtonEntity]:
    for alarm_id in coordinator.data.alarms:
        yield AbraResolveAlarmButton(coordinator, alarm_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra buttons."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


class AbraResolveAlarmButton(AbraAlarmEntity, ButtonEntity):
    """Resolve an active alarm, like pressing "resolve" in the Abra app."""

    def __init__(self, coordinator: AbraCoordinator, alarm_id: str) -> None:
        """Set up the button."""
        super().__init__(coordinator, alarm_id, "resolve")
        self._attr_translation_key = f"resolve_{self._attr_translation_key}"

    async def async_press(self) -> None:
        """Resolve the alarm."""
        await self.coordinator.async_command(
            lambda: self.coordinator.client.resolve_alarm(self.alarm_id)
        )

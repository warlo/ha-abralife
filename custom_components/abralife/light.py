"""Lights: on/off, dimmable and colour."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from homeassistant.components.light import (
    ATTR_BRIGHTNESS,
    ATTR_HS_COLOR,
    ColorMode,
    LightEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import AbraConfigEntry, AbraCoordinator
from .entity import AbraDeviceEntity, async_setup_dynamic_entities
from .models import (
    T_BRIGHTNESS,
    T_COLOR,
    T_IS_ON,
    as_bool,
    is_controllable,
    is_light,
)

PARALLEL_UPDATES = 1


def _build(coordinator: AbraCoordinator) -> Iterator[LightEntity]:
    for device_id, record in coordinator.data.devices.items():
        device = record.data
        if is_light(device) and (
            is_controllable(device, T_IS_ON) or is_controllable(device, T_BRIGHTNESS)
        ):
            yield AbraLight(coordinator, device_id)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up Abra lights."""
    async_setup_dynamic_entities(entry.runtime_data, entry, async_add_entities, _build)


def _to_ha(percent: float) -> int:
    return max(0, min(255, round(percent * 255 / 100)))


def _to_abra(brightness: int) -> int:
    # Never round a low but non-zero brightness down to 0 (which is "off").
    return max(1, round(brightness * 100 / 255)) if brightness > 0 else 0


class AbraLight(AbraDeviceEntity, LightEntity):
    """An Abra light. Brightness is 0-100 in Abra, 0-255 in Home Assistant."""

    _attr_name = None

    def __init__(self, coordinator: AbraCoordinator, device_id: str) -> None:
        """Set up the light."""
        super().__init__(coordinator, device_id, "light")
        device = coordinator.data.devices[device_id].data
        self._has_on_off = is_controllable(device, T_IS_ON)
        if is_controllable(device, T_COLOR):
            mode = ColorMode.HS
        elif is_controllable(device, T_BRIGHTNESS):
            mode = ColorMode.BRIGHTNESS
        else:
            mode = ColorMode.ONOFF
        self._attr_color_mode = mode
        self._attr_supported_color_modes = {mode}

    @property
    def is_on(self) -> bool | None:
        """On?"""
        if (attr := self.attribute(T_IS_ON)) is not None:
            return as_bool(attr.get("isOn"))
        if (attr := self.attribute(T_BRIGHTNESS)) is not None:
            return (attr.get("brightness") or 0) > 0
        return None

    @property
    def brightness(self) -> int | None:
        """Brightness 0-255."""
        attr = self.attribute(T_BRIGHTNESS)
        if attr is None or attr.get("brightness") is None:
            return None
        return _to_ha(attr["brightness"])

    @property
    def hs_color(self) -> tuple[float, float] | None:
        """Hue and saturation."""
        attr = self.attribute(T_COLOR)
        if attr is None or attr.get("hue") is None or attr.get("saturation") is None:
            return None
        return (float(attr["hue"]), float(attr["saturation"]))

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Turn on, optionally with brightness or colour."""
        client = self.coordinator.client
        has_adjustments = ATTR_BRIGHTNESS in kwargs or ATTR_HS_COLOR in kwargs
        if self._has_on_off and (not self.is_on or not has_adjustments):
            await self.coordinator.async_command(
                lambda: client.set_on(self.device_id, True),
                device_id=self.device_id,
                typename=T_IS_ON,
                optimistic={"isOn": True},
            )
        if ATTR_BRIGHTNESS in kwargs:
            level = _to_abra(kwargs[ATTR_BRIGHTNESS])
            await self.coordinator.async_command(
                lambda: client.set_brightness(self.device_id, level),
                device_id=self.device_id,
                typename=T_BRIGHTNESS,
                optimistic={"brightness": level},
            )
        elif not self._has_on_off and not self.is_on:
            await self.coordinator.async_command(
                lambda: client.set_brightness(self.device_id, 100),
                device_id=self.device_id,
                typename=T_BRIGHTNESS,
                optimistic={"brightness": 100},
            )
        if ATTR_HS_COLOR in kwargs:
            hue, saturation = kwargs[ATTR_HS_COLOR]
            await self.coordinator.async_command(
                lambda: client.set_color(self.device_id, hue, saturation),
                device_id=self.device_id,
                typename=T_COLOR,
                optimistic={"hue": hue, "saturation": saturation},
            )

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Turn off."""
        client = self.coordinator.client
        if self._has_on_off:
            await self.coordinator.async_command(
                lambda: client.set_on(self.device_id, False),
                device_id=self.device_id,
                typename=T_IS_ON,
                optimistic={"isOn": False},
            )
        else:
            await self.coordinator.async_command(
                lambda: client.set_brightness(self.device_id, 0),
                device_id=self.device_id,
                typename=T_BRIGHTNESS,
                optimistic={"brightness": 0},
            )

"""Base entities for the Abra integration."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from typing import Any

from homeassistant.core import callback
from homeassistant.helpers import device_registry as dr, entity_registry as er
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, MANUFACTURER
from .coordinator import AbraConfigEntry, AbraCoordinator
from .models import (
    T_BASIC_INFO,
    AbraData,
    AlarmRecord,
    DeviceRecord,
    HubRecord,
    find_attribute,
    pretty,
)


def home_identifier(home_id: str) -> tuple[str, str]:
    """Device registry id of a home."""
    return (DOMAIN, f"home_{home_id}")


def hub_identifier(hub_id: str) -> tuple[str, str]:
    """Device registry id of a hub."""
    return (DOMAIN, f"hub_{hub_id}")


def device_identifier(device_id: str) -> tuple[str, str]:
    """Device registry id of a device."""
    return (DOMAIN, f"device_{device_id}")


def _area(obj: dict[str, Any]) -> str | None:
    return ((obj.get("area") or {}).get("areaName")) or None


# Home Assistant 2026 links a device to its parent by registry id
# (``via_device_id``); older versions use the parent's identifier
# (``via_device``), which is deprecated and stops working in 2027.8.
_LINK_BY_REGISTRY_ID = "via_device_id" in DeviceInfo.__annotations__


def _parent_link(
    coordinator: AbraCoordinator, parent: tuple[str, str]
) -> dict[str, Any]:
    """Link to a parent device (a hub or home), in the style this HA expects.

    Parents are registered before their children; see
    ``async_register_parent_devices``.
    """
    if not _LINK_BY_REGISTRY_ID:
        return {"via_device": parent}
    devices = dr.async_get(coordinator.hass).async_get_devices(
        identifiers={parent}, config_entry_id=coordinator.config_entry.entry_id
    )
    return {"via_device_id": devices[0].id} if devices else {}


def home_device_info(home: dict[str, Any]) -> DeviceInfo:
    """A home shows up as its own device; alarms live there."""
    info = home.get("homeInfo") or {}
    return DeviceInfo(
        identifiers={home_identifier(home["id"])},
        name=info.get("nickname") or "Abra home",
        manufacturer=MANUFACTURER,
        model=pretty(info.get("homeType")) or "Home",
    )


def hub_device_info(coordinator: AbraCoordinator, record: HubRecord) -> DeviceInfo:
    """Device info for a hub."""
    hub = record.data
    info = DeviceInfo(
        identifiers={hub_identifier(hub["id"])},
        name=hub.get("name") or "Abra hub",
        manufacturer=hub.get("brandName") or MANUFACTURER,
        model=pretty(hub.get("productType")) or pretty(hub.get("hubType")) or "Hub",
        sw_version=hub.get("firmwareVersion"),
        serial_number=hub.get("serialNumber"),
        suggested_area=_area(hub),
    )
    if mac := hub.get("macAddress"):
        info["connections"] = {(CONNECTION_NETWORK_MAC, str(mac).lower())}
    info.update(_parent_link(coordinator, home_identifier(record.home_id)))  # type: ignore[typeddict-item]
    return info


def device_device_info(
    coordinator: AbraCoordinator, record: DeviceRecord
) -> DeviceInfo:
    """Device info for a device."""
    device = record.data
    basic = find_attribute(device, T_BASIC_INFO) or {}
    info = DeviceInfo(
        identifiers={device_identifier(device["id"])},
        name=device.get("name") or pretty(device.get("deviceType")) or "Abra device",
        manufacturer=((device.get("manufacturer") or {}).get("name")) or MANUFACTURER,
        model=basic.get("model") or pretty(device.get("deviceType")) or None,
        sw_version=device.get("firmwareVersion") or basic.get("firmwareVersion"),
        serial_number=device.get("serialNumber"),
        suggested_area=_area(device),
    )
    parent = (
        hub_identifier(record.hub_id)
        if record.hub_id
        else home_identifier(record.home_id)
    )
    info.update(_parent_link(coordinator, parent))  # type: ignore[typeddict-item]
    return info


def _used_homes(data: AbraData) -> set[str]:
    """Homes that have at least one hub, device or alarm."""
    return (
        {record.home_id for record in data.hubs.values()}
        | {record.home_id for record in data.alarms.values()}
        | {record.home_id for record in data.devices.values()}
    ) & data.homes.keys()


@callback
def async_register_parent_devices(coordinator: AbraCoordinator) -> None:
    """Register homes and hubs before the devices that hang off them.

    Called after every poll, so homes and hubs added later are covered too.
    Homes without hubs, devices or alarms are skipped, so no empty devices
    appear.
    """
    data = coordinator.data
    registry = dr.async_get(coordinator.hass)
    entry_id = coordinator.config_entry.entry_id
    for home_id in sorted(_used_homes(data)):
        identifier = home_identifier(home_id)
        if identifier not in coordinator.registered_parents:
            registry.async_get_or_create(
                config_entry_id=entry_id, **home_device_info(data.homes[home_id])
            )
            coordinator.registered_parents.add(identifier)
    for hub_id, record in data.hubs.items():
        identifier = hub_identifier(hub_id)
        if identifier not in coordinator.registered_parents:
            registry.async_get_or_create(
                config_entry_id=entry_id, **hub_device_info(coordinator, record)
            )
            coordinator.registered_parents.add(identifier)


def current_identifiers(coordinator: AbraCoordinator) -> set[tuple[str, str]]:
    """Device registry identifiers of everything the account has right now."""
    data = coordinator.data
    if not data:
        return set()
    return (
        {home_identifier(home_id) for home_id in _used_homes(data)}
        | {hub_identifier(hub_id) for hub_id in data.hubs}
        | {device_identifier(device_id) for device_id in data.devices}
    )


@callback
def async_remove_stale_devices(coordinator: AbraCoordinator) -> None:
    """Remove devices that are no longer on the Abra account.

    Only runs after a complete, successful poll, so a temporary API error can
    never delete devices (and the user's entity settings with them).
    """
    if not coordinator.last_update_success or not coordinator.client.homes_complete:
        return
    current = current_identifiers(coordinator)
    registry = dr.async_get(coordinator.hass)
    entry_id = coordinator.config_entry.entry_id
    for device in dr.async_entries_for_config_entry(registry, entry_id):
        ours = {ident for ident in device.identifiers if ident[0] == DOMAIN}
        if ours and not ours & current:
            registry.async_update_device(device.id, remove_config_entry_id=entry_id)
            coordinator.registered_parents.difference_update(ours)


@callback
def async_sync_devices(coordinator: AbraCoordinator) -> None:
    """Keep the device registry in step with the account after each poll."""
    async_register_parent_devices(coordinator)
    async_remove_stale_devices(coordinator)


class AbraEntity(CoordinatorEntity[AbraCoordinator]):
    """Common base."""

    _attr_has_entity_name = True


class AbraDeviceEntity(AbraEntity):
    """An entity that belongs to an Abra device."""

    def __init__(self, coordinator: AbraCoordinator, device_id: str, key: str) -> None:
        """Bind to a device."""
        super().__init__(coordinator)
        self.device_id = device_id
        self._attr_unique_id = f"device_{device_id}_{key}"
        self._attr_device_info = device_device_info(
            coordinator, coordinator.data.devices[device_id]
        )

    @property
    def device(self) -> dict[str, Any] | None:
        """Latest data for the device."""
        record = self.coordinator.data.devices.get(self.device_id)
        return record.data if record else None

    def attribute(self, typename: str) -> dict[str, Any] | None:
        """Latest value of one trait attribute."""
        return find_attribute(self.device, typename)

    @property
    def available(self) -> bool:
        """Unavailable if the device disappeared from the account."""
        return super().available and self.device is not None


class AbraHubEntity(AbraEntity):
    """An entity that belongs to a hub."""

    def __init__(self, coordinator: AbraCoordinator, hub_id: str, key: str) -> None:
        """Bind to a hub."""
        super().__init__(coordinator)
        self.hub_id = hub_id
        self._attr_unique_id = f"hub_{hub_id}_{key}"
        self._attr_device_info = hub_device_info(
            coordinator, coordinator.data.hubs[hub_id]
        )

    @property
    def hub(self) -> dict[str, Any] | None:
        """Latest data for the hub."""
        record = self.coordinator.data.hubs.get(self.hub_id)
        return record.data if record else None

    @property
    def available(self) -> bool:
        """Unavailable if the hub disappeared."""
        return super().available and self.hub is not None


class AbraAlarmEntity(AbraEntity):
    """An entity for one home-level alarm, shown on the home device."""

    def __init__(self, coordinator: AbraCoordinator, alarm_id: str, key: str) -> None:
        """Bind to an alarm."""
        super().__init__(coordinator)
        self.alarm_id = alarm_id
        record = coordinator.data.alarms[alarm_id]
        self._attr_unique_id = f"alarm_{alarm_id}_{key}"
        self._attr_device_info = home_device_info(
            coordinator.data.homes[record.home_id]
        )
        self._attr_translation_key = alarm_translation_key(record)

    @property
    def alarm(self) -> dict[str, Any] | None:
        """Latest data for the alarm."""
        record = self.coordinator.data.alarms.get(self.alarm_id)
        return record.data if record else None

    @property
    def available(self) -> bool:
        """Unavailable if the alarm disappeared."""
        return super().available and self.alarm is not None


def alarm_translation_key(record: AlarmRecord) -> str:
    """``WaterAlarm`` -> ``water_alarm``."""
    return {
        "WaterAlarm": "water_alarm",
        "FireAlarm": "fire_alarm",
        "SecurityAlarm": "security_alarm",
        "BurglarAlarm": "burglar_alarm",
        "ManOverboardAlarm": "man_overboard_alarm",
    }.get(str(record.data.get("__typename")), "alarm")


def async_setup_dynamic_entities(
    coordinator: AbraCoordinator,
    entry: AbraConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
    build: Callable[[AbraCoordinator], Iterable[Entity]],
) -> None:
    """Add entities now, and again whenever new devices or alarms show up."""
    known: set[str] = set()
    last_shape: frozenset[tuple[str, ...]] | None = None

    @callback
    def _add_new() -> None:
        nonlocal last_shape
        # Only rebuild when devices, hubs, alarms or reported attributes change.
        shape = coordinator.data.shape()
        if shape == last_shape:
            return
        last_shape = shape
        if known:
            # Drop ids removed from the entity registry so a re-paired device
            # gets its entities back without reloading.
            registry = er.async_get(coordinator.hass)
            existing = {
                entity_entry.unique_id
                for entity_entry in er.async_entries_for_config_entry(
                    registry, entry.entry_id
                )
                if entity_entry.unique_id
            }
            known.intersection_update(existing)
        new = [
            entity
            for entity in build(coordinator)
            if entity.unique_id is not None and entity.unique_id not in known
        ]
        if new:
            known.update(entity.unique_id for entity in new if entity.unique_id)
            async_add_entities(new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))

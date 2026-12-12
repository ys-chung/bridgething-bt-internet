"""Companion link status."""

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import CONF_MAC
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import CONNECTION_BLUETOOTH, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from . import BridgeEntry
from .const import DOMAIN


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the link sensor."""
    async_add_entities([LinkSensor(entry)])


class LinkSensor(CoordinatorEntity[DataUpdateCoordinator[bool]], BinarySensorEntity):
    """Show the companion link, independent of which gateway is primary."""

    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _attr_has_entity_name = True
    _attr_name = None

    def __init__(self, entry: BridgeEntry) -> None:
        super().__init__(entry.runtime_data)
        mac = entry.data[CONF_MAC]
        self._attr_unique_id = f"{mac}_link"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, mac)},
            connections={(CONNECTION_BLUETOOTH, mac)},
            name=entry.title,
            manufacturer="Spotify",
            model="Car Thing",
        )

    @property
    def is_on(self) -> bool:
        return self.coordinator.data

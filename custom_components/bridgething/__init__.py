"""Manage one local bridgething companion per Car Thing."""

import logging
import shutil
from pathlib import Path

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_MAC, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .const import DOMAIN
from .gateway import prepare_gateway, supervise

_LOGGER = logging.getLogger(__name__)
PLATFORMS = [Platform.BINARY_SENSOR]
type BridgeEntry = ConfigEntry[DataUpdateCoordinator[bool]]


def _state_dir(hass: HomeAssistant, entry: BridgeEntry) -> Path:
    return Path(hass.config.path(".storage", DOMAIN, entry.entry_id))


async def async_setup_entry(hass: HomeAssistant, entry: BridgeEntry) -> bool:
    """Start the gateway independently of whether its sensor is enabled."""
    state = _state_dir(hass, entry)
    try:
        binary = await hass.async_add_executor_job(prepare_gateway, state)
    except OSError as err:
        raise ConfigEntryError(f"Cannot prepare bridgething gateway: {err}") from err

    coordinator = entry.runtime_data = DataUpdateCoordinator[bool](
        hass, _LOGGER, name=DOMAIN, config_entry=entry
    )
    coordinator.async_set_updated_data(False)
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    entry.async_create_background_task(
        hass,
        supervise(
            binary,
            state,
            entry.data[CONF_MAC],
            hass.config.time_zone,
            coordinator.async_set_updated_data,
        ),
        "bridgething gateway",
    )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: BridgeEntry) -> bool:
    """HA cancels and awaits the entry's background task on successful unload."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: BridgeEntry) -> None:
    """Remove companion data on deletion, preserving it across reloads."""
    try:
        await hass.async_add_executor_job(shutil.rmtree, _state_dir(hass, entry))
    except FileNotFoundError:
        pass

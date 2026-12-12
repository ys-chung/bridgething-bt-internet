"""Configure a local Car Thing by scanning or entering a paired address."""

import asyncio
import logging
import re

import probatio
from dbus_fast.errors import DBusError
from homeassistant.config_entries import ConfigFlow, ConfigFlowResult
from homeassistant.const import CONF_MAC
from homeassistant.core import callback

from .bluez import Device, PairingAgent, discover
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


class BridgeFlow(ConfigFlow, domain=DOMAIN):
    """Pair a Car Thing or reuse its existing host bond."""

    _devices: dict[str, Device]
    _agent: PairingAgent
    _pairing: asyncio.Task | None = None
    _mac: str

    async def async_step_user(self, user_input=None) -> ConfigFlowResult:
        errors = {}
        if user_input is not None:
            mac = user_input.get(CONF_MAC, "").strip().upper().replace("-", ":")
            if not mac:
                try:
                    self._devices = await discover()
                except (DBusError, OSError) as err:
                    _LOGGER.warning("Bluetooth discovery failed: %s", err)
                    errors["base"] = "bluetooth"
                else:
                    if self._devices:
                        return await self.async_step_select()
                    errors["base"] = "no_devices"
            elif re.fullmatch(r"(?:[0-9A-F]{2}:){5}[0-9A-F]{2}", mac):
                await self.async_set_unique_id(mac)
                self._abort_if_unique_id_configured()
                return self._create(mac)
            else:
                errors[CONF_MAC] = "invalid_mac"
        return self.async_show_form(
            step_id="user",
            data_schema=probatio.Schema({probatio.Optional(CONF_MAC): str}),
            errors=errors,
        )

    async def async_step_select(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            choices = {
                mac: f"{device.name} ({mac})" for mac, device in self._devices.items()
            }
            return self.async_show_form(
                step_id="select",
                data_schema=probatio.Schema(
                    {probatio.Required(CONF_MAC): probatio.In(choices)}
                ),
            )

        self._mac = user_input[CONF_MAC]
        await self.async_set_unique_id(self._mac)
        self._abort_if_unique_id_configured()
        device = self._devices[self._mac]
        if device.paired:
            return self._create(self._mac)

        self._agent = PairingAgent(device)
        self._pairing = self.hass.async_create_background_task(
            self._pair(), "bridgething pairing"
        )
        await asyncio.wait(
            (self._pairing, self._agent.pin), return_when=asyncio.FIRST_COMPLETED
        )
        if self._pairing.done():
            return await self._finish()
        return await self.async_step_confirm()

    async def _pair(self) -> bool:
        try:
            return await self._agent.pair()
        except (DBusError, OSError) as err:
            _LOGGER.warning("Bluetooth pairing failed: %s", err)
            return False

    async def async_step_confirm(self, user_input=None) -> ConfigFlowResult:
        if user_input is None:
            return self.async_show_form(
                step_id="confirm",
                data_schema=probatio.Schema({}),
                description_placeholders={"pin": self._agent.pin.result()},
            )
        self._agent.confirmed.set()
        return await self._finish()

    async def _finish(self) -> ConfigFlowResult:
        if await self._pairing:
            return self._create(self._mac)
        return self.async_abort(reason="pairing_failed")

    def _create(self, mac: str) -> ConfigFlowResult:
        return self.async_create_entry(
            title=f"Car Thing {mac[-5:]}", data={CONF_MAC: mac}
        )

    @callback
    def async_remove(self) -> None:
        if self._pairing and not self._pairing.done():
            self._pairing.cancel()

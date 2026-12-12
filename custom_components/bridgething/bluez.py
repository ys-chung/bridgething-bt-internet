"""Bluetooth Classic discovery and numeric comparison through local BlueZ."""

import asyncio
from dataclasses import dataclass

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import ServiceInterface, method

ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
AGENT_PATH = "/bridgething/agent"


@dataclass(frozen=True)
class Device:
    path: str
    name: str
    paired: bool


async def _call(bus, path, interface, member, signature="", body=None):
    reply = await bus.call(
        Message(
            destination="org.bluez",
            path=path,
            interface=interface,
            member=member,
            signature=signature,
            body=body or [],
        )
    )
    if reply.message_type == MessageType.ERROR:
        raise DBusError(reply.error_name, reply.body[0] if reply.body else member)
    return reply.body


async def _objects(bus):
    return (
        await _call(bus, "/", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects")
    )[0]


async def discover() -> dict[str, Device]:
    """Scan on the local controller without disturbing other clients' scan sessions."""
    async with asyncio.timeout(20):
        bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
        try:
            objects = await _objects(bus)
            adapter = next(
                (
                    path
                    for path, interfaces in objects.items()
                    if ADAPTER in interfaces and interfaces[ADAPTER]["Powered"].value
                ),
                None,
            )
            if not adapter:
                raise OSError("No powered local Bluetooth controller")

            await _call(
                bus,
                adapter,
                ADAPTER,
                "SetDiscoveryFilter",
                "a{sv}",
                [{"Transport": Variant("s", "bredr")}],
            )
            await _call(bus, adapter, ADAPTER, "StartDiscovery")
            await asyncio.sleep(10)
            devices = {}
            for path, interfaces in (await _objects(bus)).items():
                props = interfaces.get(DEVICE)
                if (
                    not props
                    or not path.startswith(adapter + "/")
                    or "Class" not in props
                ):
                    continue
                name = props["Alias"].value
                if name.casefold().startswith("car thing"):
                    devices[props["Address"].value] = Device(
                        path, name, props["Paired"].value
                    )
            return devices
        finally:
            # BlueZ releases only this client's discovery session on disconnect.
            bus.disconnect()


class PairingAgent(ServiceInterface):
    """Handle comparison for one outgoing Pair call, never take over the default agent."""

    def __init__(self, device: Device):
        super().__init__("org.bluez.Agent1")
        self.device = device
        self.pin = asyncio.get_running_loop().create_future()
        self.confirmed = asyncio.Event()

    @method(name="RequestConfirmation")
    async def request_confirmation(self, path: "o", passkey: "u"):  # noqa: F821, UP037
        if path != self.device.path or self.pin.done():
            raise DBusError("org.bluez.Error.Rejected", "Unexpected device")
        self.pin.set_result(f"{passkey:06d}")
        try:
            async with asyncio.timeout(30):
                await self.confirmed.wait()
        except TimeoutError as err:
            raise DBusError("org.bluez.Error.Rejected", "Confirmation expired") from err

    async def pair(self) -> bool:
        """Scope agent registration to a private, time-limited bus connection."""
        async with asyncio.timeout(60):
            bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
            try:
                bus.export(AGENT_PATH, self)
                await _call(
                    bus,
                    "/org/bluez",
                    "org.bluez.AgentManager1",
                    "RegisterAgent",
                    "os",
                    [AGENT_PATH, "DisplayYesNo"],
                )
                await _call(bus, self.device.path, DEVICE, "Pair")
                await _call(
                    bus,
                    self.device.path,
                    "org.freedesktop.DBus.Properties",
                    "Set",
                    "ssv",
                    [DEVICE, "Trusted", Variant("b", True)],
                )
                return True
            finally:
                bus.disconnect()

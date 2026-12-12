"""Bluetooth Classic discovery and numeric comparison through local BlueZ."""

import asyncio
import logging
from contextlib import asynccontextmanager
from dataclasses import dataclass

from dbus_fast import BusType, Message, MessageType, Variant
from dbus_fast.aio import MessageBus
from dbus_fast.errors import DBusError
from dbus_fast.service import ServiceInterface, method

ADAPTER = "org.bluez.Adapter1"
DEVICE = "org.bluez.Device1"
CLASSIC = "org.bluez.Bearer.BREDR1"
GATEWAY_UUID = "dead0000-854d-408e-81f0-fb6147f918fd"
AGENT_PATH = "/bridgething/agent"
_LOGGER = logging.getLogger(__name__)
_PAIR_LOCK = asyncio.Lock()


@dataclass(frozen=True)
class Device:
    path: str
    name: str
    paired: bool
    preferred_bearer: str | None = None


def _bonded(interfaces) -> bool:
    """A BLE pairing alone cannot authenticate an RFCOMM connection."""
    props = interfaces.get(CLASSIC, interfaces.get(DEVICE, {}))
    state = props.get("Bonded", props.get("Paired"))
    return state is not None and state.value


async def _set_property(bus, path, name, value, interface=DEVICE):
    await _call(
        bus,
        path,
        "org.freedesktop.DBus.Properties",
        "Set",
        "ssv",
        [interface, name, value],
    )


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


@asynccontextmanager
async def _pairing_window(bus, path):
    """Allow Linux to request a persistent key only during an explicit Pair."""
    adapter = path.rsplit("/", 1)[0]
    settings = (await _objects(bus))[adapter][ADAPTER]
    if settings["Pairable"].value:
        yield
        return

    # BlueZ also closes the window if Core exits before our finally block.
    original = settings["PairableTimeout"]
    await _set_property(bus, adapter, "PairableTimeout", Variant("u", 45), ADAPTER)
    try:
        await _set_property(bus, adapter, "Pairable", Variant("b", True), ADAPTER)
        yield
    finally:
        # If disabling fails, leave the safety timeout in place.
        await _set_property(bus, adapter, "Pairable", Variant("b", False), ADAPTER)
        await _set_property(bus, adapter, "PairableTimeout", original, ADAPTER)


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
                if not props or not path.startswith(adapter + "/"):
                    continue
                # Class is optional, especially when LE discovery ran first.
                gateway = "UUIDs" in props and GATEWAY_UUID in props["UUIDs"].value
                if CLASSIC not in interfaces and "Class" not in props and not gateway:
                    continue
                name = props["Alias"].value
                if gateway or name.casefold().startswith("car thing"):
                    preferred = props.get("PreferredBearer")
                    devices[props["Address"].value] = Device(
                        path,
                        name,
                        _bonded(interfaces),
                        preferred.value if preferred else None,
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
        async with asyncio.timeout(60), _PAIR_LOCK:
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
                path = self.device.path
                # Otherwise BlueZ may pick LE based on the last advertisement.
                previous = self.device.preferred_bearer
                change = previous is not None and previous != "bredr"
                if change:
                    await _set_property(
                        bus, path, "PreferredBearer", Variant("s", "bredr")
                    )
                try:
                    async with _pairing_window(bus, path):
                        await _call(bus, path, DEVICE, "Pair")
                    async with asyncio.timeout(5):
                        while not _bonded((await _objects(bus)).get(path, {})):
                            await asyncio.sleep(0.25)
                finally:
                    if change:
                        try:
                            await _set_property(
                                bus, path, "PreferredBearer", Variant("s", previous)
                            )
                        except DBusError as err:
                            # BlueZ can remove a failed, unbonded device immediately.
                            # Preserve the original authentication error.
                            _LOGGER.debug("Cannot restore bearer preference: %s", err)
                await _set_property(bus, path, "Trusted", Variant("b", True))
                return True
            finally:
                bus.disconnect()

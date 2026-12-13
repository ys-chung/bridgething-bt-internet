"""Exercise the custom integration with a real Home Assistant Core event loop."""

import asyncio
import logging
import os
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
import pytest_asyncio
from homeassistant import bootstrap, loader
from homeassistant.config_entries import ConfigEntries, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType

from custom_components import bridgething
from custom_components.bridgething import bluez, config_flow, gateway

MAC = "AA:BB:CC:DD:EE:FF"
DOMAIN = "bridgething"
pytestmark = pytest.mark.asyncio


@pytest_asyncio.fixture
async def hass(tmp_path, monkeypatch):
    (tmp_path / "custom_components").symlink_to(Path("custom_components").resolve())
    hass = HomeAssistant(str(tmp_path))
    hass.config.skip_pip = True
    loader.async_setup(hass)
    hass.config_entries = ConfigEntries(hass, {})
    await bootstrap.async_load_base_functionality(hass)

    # Exercise a real subprocess and both edges of the status protocol.
    binary = tmp_path / "bt-gateway"
    binary.write_text("""#!/bin/sh
trap 'exit 0' INT
echo $$ > "$DATA_DIR/pid"
echo "$CARTHING_MAC $GATEWAY_STATUS $TZ" > "$DATA_DIR/env"
printf '\033[2m2026-12-13T08:55:17Z\033[0m \033[33m WARN\033[0m bridgething: link failed\n' >&2
echo "2026-12-13T08:55:19Z DEBUG bt_gateway: car thing not reachable" >&2
echo "thread 'main' panicked" >&2
echo linked
while [ ! -e "$DATA_DIR/drop" ]; do sleep 0.05; done
echo disconnected
while true; do sleep 0.05; done
""")
    monkeypatch.setattr(gateway, "BINARY", binary)

    def prepare(state):
        with monkeypatch.context() as context:
            context.setattr(gateway, "sys", type("System", (), {"platform": "linux"}))
            context.setattr(
                gateway,
                "platform",
                type("Platform", (), {"machine": lambda: "aarch64"}),
            )
            return gateway.prepare_gateway(state)

    monkeypatch.setattr(bridgething, "prepare_gateway", prepare)
    yield hass
    await hass.async_stop(force=True)


def gateway_logs(caplog):
    return [
        (record.levelno, record.getMessage())
        for record in caplog.records
        if record.name == gateway.__name__
    ]


async def wait_until(predicate):
    async with asyncio.timeout(5):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_gateway(hass, tmp_path, caplog):
    caplog.set_level(logging.DEBUG, logger=gateway.__name__)
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"})
    assert result["step_id"] == "user"
    result = await flow.async_configure(result["flow_id"], {"mac": "invalid"})
    assert result["errors"] == {"mac": "invalid_mac"}
    result = await flow.async_configure(result["flow_id"], {"mac": "aa-bb-cc-dd-ee-ff"})
    assert result["type"] == FlowResultType.CREATE_ENTRY
    entry = result["result"]
    assert entry.unique_id == MAC
    assert entry.state == ConfigEntryState.LOADED
    duplicate = await flow.async_init(
        DOMAIN, context={"source": "user"}, data={"mac": MAC}
    )
    assert duplicate["reason"] == "already_configured"

    state = tmp_path / ".storage" / DOMAIN / entry.entry_id
    await wait_until(lambda: entry.runtime_data.data)
    pid = int((state / "pid").read_text())
    assert (state / "env").read_text().strip() == f"{MAC} 1 {hass.config.time_zone}"
    (sensor,) = hass.states.async_all("binary_sensor")
    assert sensor.state == "on"
    # The helper's stderr reaches HA's logger at its own level, without colour.
    await wait_until(lambda: len(gateway_logs(caplog)) == 3)
    assert gateway_logs(caplog) == [
        (logging.WARNING, "bridgething: link failed"),
        (logging.DEBUG, "bt_gateway: car thing not reachable"),
        (logging.WARNING, "thread 'main' panicked"),
    ]
    (state / "drop").touch()
    await wait_until(lambda: hass.states.get(sensor.entity_id).state == "off")
    assert await hass.config_entries.async_unload(entry.entry_id)
    with pytest.raises(ProcessLookupError):
        os.kill(pid, 0)
    assert state.exists()
    await hass.config_entries.async_remove(entry.entry_id)
    assert not state.exists()


@pytest.mark.parametrize("confirm", [True, False])
async def test_pairing(hass, monkeypatch, confirm):
    device = bluez.Device("/org/bluez/hci0/dev_AA_BB_CC_DD_EE_FF", "Car Thing", False)
    monkeypatch.setattr(config_flow, "discover", AsyncMock(return_value={MAC: device}))
    closed = asyncio.Event()

    async def pair(agent):
        try:
            await bluez.PairingAgent.request_confirmation.__wrapped__(
                agent, device.path, 123
            )
            return True
        finally:
            closed.set()

    monkeypatch.setattr(bluez.PairingAgent, "pair", pair)
    flow = hass.config_entries.flow
    result = await flow.async_init(DOMAIN, context={"source": "user"}, data={})
    assert result["step_id"] == "select"
    result = await flow.async_configure(result["flow_id"], {"mac": MAC})
    assert result["step_id"] == "confirm"
    assert result["description_placeholders"] == {"pin": "000123"}
    assert not closed.is_set()
    if confirm:
        result = await flow.async_configure(result["flow_id"], {})
        assert result["result"].unique_id == MAC
        await hass.config_entries.async_unload(result["result"].entry_id)
    else:
        flow.async_abort(result["flow_id"])
        assert not hass.config_entries.async_entries(DOMAIN)
    await asyncio.wait_for(closed.wait(), 1)


async def test_discover_classic_only(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from dbus_fast import Variant

    def device(name):
        return {
            "Alias": Variant("s", name),
            "Address": Variant("s", MAC),
            "Paired": Variant("b", True),
        }

    adapter = "/org/bluez/hci0"
    devices = {
        adapter: {bluez.ADAPTER: {"Powered": Variant("b", True)}},
        adapter + "/classic": {
            bluez.DEVICE: {**device("Car Thing"), "Class": Variant("u", 0x7C0000)}
        },
        adapter + "/le": {bluez.DEVICE: device("Car Thing LE")},
        adapter + "/other": {
            bluez.DEVICE: {**device("Speaker"), "Class": Variant("u", 0x1234)}
        },
    }
    bus = Mock()
    bus.connect = AsyncMock(return_value=bus)
    bus.call = AsyncMock(
        return_value=SimpleNamespace(
            message_type=bluez.MessageType.METHOD_RETURN, body=[devices]
        )
    )
    monkeypatch.setattr(bluez, "MessageBus", Mock(return_value=bus))
    monkeypatch.setattr(
        bluez, "asyncio", SimpleNamespace(sleep=AsyncMock(), timeout=asyncio.timeout)
    )
    assert await bluez.discover() == {
        MAC: bluez.Device(adapter + "/classic", "Car Thing", True)
    }
    calls = [call.args[0] for call in bus.call.await_args_list]
    assert [msg.member for msg in calls] == [
        "GetManagedObjects",
        "SetDiscoveryFilter",
        "StartDiscovery",
        "GetManagedObjects",
    ]
    assert calls[1].body[0]["Transport"].value == "bredr"
    bus.disconnect.assert_called_once()


async def test_unexpected_pairing_rejected():
    agent = bluez.PairingAgent(bluez.Device("/selected", "Car Thing", False))
    with pytest.raises(bluez.DBusError):
        await bluez.PairingAgent.request_confirmation.__wrapped__(agent, "/other", 123)
    assert not agent.pin.done()


async def test_restart_after_crash(hass, tmp_path, monkeypatch):
    monkeypatch.setattr(gateway, "RESTART_DELAY", 0.1)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}, data={"mac": MAC}
    )
    entry = result["result"]
    state = tmp_path / ".storage" / DOMAIN / entry.entry_id
    await wait_until(lambda: entry.runtime_data.data)
    pid = (state / "pid").read_text()
    os.kill(int(pid), 9)
    await wait_until(lambda: not entry.runtime_data.data)
    await wait_until(lambda: entry.runtime_data.data)
    assert pid != (state / "pid").read_text()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.parametrize("fail", [False, True])
async def test_dual_mode_pairing(monkeypatch, fail):
    """An LE bond and missing Class must not hide an unbonded Classic bearer."""
    from unittest.mock import Mock

    from dbus_fast import Variant

    adapter = "/org/bluez/hci0"
    path = adapter + "/dual"
    classic = {"Bonded": Variant("b", False)}
    objects = {
        adapter: {
            bluez.ADAPTER: {
                "Powered": Variant("b", True),
                "Pairable": Variant("b", False),
                "PairableTimeout": Variant("u", 0),
            }
        },
        path: {
            bluez.CLASSIC: classic,
            bluez.DEVICE: {
                "Address": Variant("s", MAC),
                "Alias": Variant("s", "Car Thing"),
                "PreferredBearer": Variant("s", "last-used"),
                "Paired": Variant("b", True),
                "Bonded": Variant("b", True),
            },
        },
    }
    bus = Mock()
    bus.connect = AsyncMock(return_value=bus)
    monkeypatch.setattr(bluez, "MessageBus", Mock(return_value=bus))
    monkeypatch.setattr(bluez, "_objects", AsyncMock(return_value=objects))
    monkeypatch.setattr(bluez.asyncio, "sleep", AsyncMock())
    actions = []

    async def call(bus, obj, interface, member, signature="", body=None):
        if member == "Set":
            actions.append((body[1], body[2].value))
        if member == "Pair":
            actions.append("Pair")
            if fail:
                raise OSError("Pair failed")
            classic["Bonded"] = Variant("b", True)

    monkeypatch.setattr(bluez, "_call", call)
    device = (await bluez.discover())[MAC]
    assert not device.paired
    agent = bluez.PairingAgent(device)
    if fail:
        with pytest.raises(OSError):
            await agent.pair()
    else:
        assert await agent.pair()
    expected = [
        ("PreferredBearer", "bredr"),
        ("PairableTimeout", 45),
        ("Pairable", True),
        "Pair",
        ("Pairable", False),
        ("PairableTimeout", 0),
        ("PreferredBearer", "last-used"),
    ]
    if not fail:
        expected.append(("Trusted", True))
    assert actions == expected
    assert bus.disconnect.call_count == 2


@pytest.mark.parametrize("pairable", [True, False])
async def test_pairing_window_cancelled(monkeypatch, pairable):
    from dbus_fast import Variant

    adapter = "/org/bluez/hci0"
    settings = {
        "Pairable": Variant("b", pairable),
        "PairableTimeout": Variant("u", 123),
    }
    monkeypatch.setattr(
        bluez, "_objects", AsyncMock(return_value={adapter: {bluez.ADAPTER: settings}})
    )
    setter = AsyncMock()
    monkeypatch.setattr(bluez, "_set_property", setter)
    with pytest.raises(asyncio.CancelledError):
        async with bluez._pairing_window(None, adapter + "/device"):
            raise asyncio.CancelledError
    actions = [(c.args[2], c.args[3].value) for c in setter.await_args_list]
    assert actions == (
        []
        if pairable
        else [
            ("PairableTimeout", 45),
            ("Pairable", True),
            ("Pairable", False),
            ("PairableTimeout", 123),
        ]
    )

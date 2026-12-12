"""Run the bundled Linux companion without exposing a network API."""

import asyncio
import logging
import platform
import signal
import sys
from collections.abc import Callable
from pathlib import Path

_LOGGER = logging.getLogger(__name__)
BINARY = Path(__file__).with_name("bt-gateway")
RESTART_DELAY = 30


def prepare_gateway(state: Path) -> Path:
    """Restore the executable bit lost during HACS ZIP extraction."""
    if sys.platform != "linux" or platform.machine() not in ("aarch64", "arm64"):
        raise OSError("This release requires 64-bit ARM Linux")
    if not BINARY.is_file():
        raise FileNotFoundError(
            "Install the bridgething.zip release with the bundled gateway"
        )
    BINARY.chmod(0o755)
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    return BINARY


async def _stop(process: asyncio.subprocess.Process) -> None:
    """Let the companion end its session, then reap even a stuck child."""
    if process.returncode is None:
        try:
            process.send_signal(signal.SIGINT)
            async with asyncio.timeout(5):
                await process.wait()
        except TimeoutError:
            process.kill()
        except ProcessLookupError:
            pass
    await process.wait()


async def supervise(
    binary: Path, state: Path, mac: str, timezone: str, update: Callable[[bool], None]
) -> None:
    """Restart crashed helpers. Normal Bluetooth retries belong to the companion."""
    while True:
        try:
            process = await asyncio.create_subprocess_exec(
                binary,
                env={
                    "CARTHING_MAC": mac,
                    "DATA_DIR": str(state),
                    "GATEWAY_NAME": "Home Assistant",
                    "GATEWAY_STATUS": "1",
                    "RUST_LOG": "warn",
                    "TZ": timezone,
                },
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
            )
            try:
                assert process.stdout is not None
                async for line in process.stdout:
                    if line in (b"linked\n", b"disconnected\n"):
                        update(line == b"linked\n")
                _LOGGER.warning(
                    "Gateway exited with status %s, restarting", await process.wait()
                )
            finally:
                update(False)
                await _stop(process)
        except OSError as err:
            _LOGGER.error("Cannot run bridgething gateway: %s", err)
        await asyncio.sleep(RESTART_DELAY)

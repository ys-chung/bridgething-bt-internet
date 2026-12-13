"""Run the bundled Linux companion without exposing a network API."""

import asyncio
import logging
import platform
import re
import signal
import sys
from collections.abc import Callable
from pathlib import Path

_LOGGER = logging.getLogger(__name__)
BINARY = Path(__file__).with_name("bt-gateway")
RESTART_DELAY = 30
# The helper logs connect attempts at debug and the companion core at info.
# Python's logger level decides what reaches HA, so "Enable debug logging"
# takes effect without restarting the helper.
RUST_LOG = "info,bt_gateway=debug"
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
_LINE = re.compile(r"^\S+\s+(TRACE|DEBUG|INFO|WARN|ERROR)\s+(.*)$")
_LEVELS = {
    "TRACE": logging.DEBUG,
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARN": logging.WARNING,
    "ERROR": logging.ERROR,
}


async def _forward_logs(stream: asyncio.StreamReader) -> None:
    """Re-log the helper's tracing output at its own level, minus the timestamp.

    Keeps draining until EOF: if stderr stopped being read, the helper would
    block on its next log write.
    """
    while True:
        try:
            raw = await stream.readline()
        except ValueError:
            # asyncio discards a line over the reader's limit; skip it.
            _LOGGER.debug("Dropped an overlong gateway log line")
            continue
        if not raw:
            return
        line = _ANSI.sub("", raw.decode(errors="replace")).rstrip()
        if not line:
            continue
        if match := _LINE.match(line):
            _LOGGER.log(_LEVELS[match[1]], "%s", match[2])
        else:
            # Panics and anything else that bypasses tracing.
            _LOGGER.warning("%s", line)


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
                    "NO_COLOR": "1",
                    "RUST_LOG": RUST_LOG,
                    "TZ": timezone,
                },
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
            assert process.stdout is not None and process.stderr is not None
            logs = asyncio.create_task(_forward_logs(process.stderr))
            try:
                async for line in process.stdout:
                    if line in (b"linked\n", b"disconnected\n"):
                        update(line == b"linked\n")
                status = await process.wait()
                # Keep the helper's last words, such as a panic, ahead of this line.
                await asyncio.wait({logs}, timeout=5)
                _LOGGER.warning("Gateway exited with status %s, restarting", status)
            finally:
                update(False)
                await _stop(process)
                logs.cancel()
        except OSError as err:
            _LOGGER.error("Cannot run bridgething gateway: %s", err)
        await asyncio.sleep(RESTART_DELAY)

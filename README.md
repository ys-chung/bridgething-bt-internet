# bridgething-bt-internet

Give a [bridgething](https://bridgething.com) Car Thing internet over Bluetooth through Home Assistant or a Linux host, so it keeps working when your phone isn't around.

The Car Thing has no Wi-Fi. bridgething normally reaches the internet through the companion app on your phone, or through the desktop app over a USB cable. This project is a small headless gateway that does the same job over Bluetooth from any Linux machine with an adapter, such as a home server in the same room.

## How it works

The bridgething daemon on the Car Thing serves its gateway protocol on Bluetooth RFCOMM (service `dead0000-854d-408e-81f0-fb6147f918fd`, channel 1). The phone app connects there. `bt-gateway` dials the same channel and runs bridgething's own shared companion core (`bridgething-companion`, the code behind the phone and desktop apps) on that link. The Car Thing's HTTP, WebSocket and tunnel requests then go out through this machine.

The daemon can hold several gateways at once and elects a primary one. A gateway that is playing media wins; otherwise the most recent claim wins. When your phone is in range and playing, it takes over. When it leaves, this gateway carries the traffic.

## What works

- Webapps that need the internet: browser, weather, calendar, Home Assistant, and so on. The browser and weather were tested on device.

Not wired up yet: OTA updates and installs from the app store, which the phone and desktop apps drive themselves. Phone-only features (notifications, phone calls, your phone's now-playing) still need the phone. Throughput is limited by Bluetooth to about 1.5 Mbps.

## Home Assistant with HACS

The integration requires Home Assistant on **ARM64 Linux** with a local Bluetooth Classic adapter. HACS checks the minimum supported Core version. The integration bundles a static gateway executable built against bridgething **0.17.1**. Use a matching Car Thing daemon. The earlier standalone gateway was tested on 0.13.1.

### Install and pair

1. [Install and configure HACS](https://www.hacs.xyz/docs/use/download/download/) if needed. Check that the local adapter is powered. A remote Bluetooth LE proxy cannot carry RFCOMM.
2. Open HACS, select the three-dot menu, then **Custom repositories**. Add `https://github.com/ys-chung/bridgething-bt-internet` as **Integration**. [Open this repository in HACS](https://my.home-assistant.io/redirect/hacs_repository/?owner=ys-chung&repository=bridgething-bt-internet&category=integration).
3. Download **bridgething Bluetooth Gateway** from a published release and restart Home Assistant. Only the release ZIP contains the ARM64 executable.
4. Go to **Settings → Devices & services → Add integration** and select [bridgething Bluetooth Gateway](https://my.home-assistant.io/redirect/config_flow_start/?domain=bridgething).
5. Put the Car Thing in pairing mode. Leave the address empty and submit to scan for 10 seconds. Select your device, compare the PIN and confirm on both sides if it matches. Pairing uses the first powered local controller. If pairing is off, the integration turns it on for the pairing request with a 45-second timeout and restores the previous settings afterward. Other nearby devices can request pairing during that window. The integration trusts the selected device after verifying its Classic bond. If already paired with this host, enter its Bluetooth Classic address directly to skip scanning.
6. Open the new device's connectivity sensor. **Connected** means the companion link is up. To verify internet access, disconnect the phone and try the weather app on the Car Thing. The sensor does not track which gateway is primary.

If scanning fails, check the adapter in Home Assistant and look for `bridgething` in **Settings → System → Logs**. If needed, pair from a host shell with `bluetoothctl` as described below, then enter the MAC in the integration. A renamed device may need this manual path.

### Operation

- Home Assistant starts one gateway per config entry, supplies its time zone and restarts a crashed process after 30 seconds. The gateway retries an out-of-range device automatically. Disable the entry to stop the process.
- Gateway warnings appear in **Settings → System → Logs**. If the sensor stays off, select **Enable debug logging** on the integration's page to log each connection attempt and why it failed. It takes effect without a restart.
- No separate container, access token, YAML configuration or compiler is required. For a manual installation, extract the contents of [bridgething.zip](https://github.com/ys-chung/bridgething-bt-internet/releases/latest/download/bridgething.zip) into `/config/custom_components/bridgething/` and restart Home Assistant.
- The helper runs with Home Assistant's OS permissions. Only pair a device you trust. Its apps can make network requests through the host, including to local network destinations.
- State, cache and secrets live under `/config/.storage/bridgething/<entry_id>/`. Removing the config entry deletes that data. The Bluetooth bond remains on the host.
- Run only one copy of this gateway per Car Thing on a given host. Skip the Docker steps when using HACS.

## Standalone Docker requirements

- A Linux host with a Bluetooth adapter and BlueZ (`bluetoothd`) running.
- Docker with Compose.
- A Car Thing running bridgething 0.17.1.

## Docker setup

### 1. Enable Bluetooth on the host

```sh
sudo systemctl enable --now bluetooth
bluetoothctl show   # should list a powered controller
```

### 2. Pair the Car Thing

Put the Car Thing in pairing mode, then on the host:

```sh
bluetoothctl
[bluetoothctl]> scan on              # wait for "Car Thing (SN: ...)", note its address
[bluetoothctl]> scan off
[bluetoothctl]> agent DisplayYesNo
[bluetoothctl]> default-agent
[bluetoothctl]> pairable on
[bluetoothctl]> pair AA:BB:CC:DD:EE:FF   # answer "yes" here and confirm the PIN on the Car Thing
[bluetoothctl]> trust AA:BB:CC:DD:EE:FF
[bluetoothctl]> pairable off
```

The pairing keys live in the host's `bluetoothd`, so the container doesn't need them.

### 3. Run it

```sh
cp .env.example .env    # set CARTHING_MAC to the address from step 2
docker compose up -d
docker compose logs -f
```

A working link logs `a peer link is up`. The gateway retries with backoff when the Car Thing is off or out of range.

## Docker security notes

- The container uses `network_mode: host`, because Linux only allows Bluetooth sockets in the host network namespace. It opens no listening ports, so host firewall rules such as ufw are unaffected.
- It runs as a non-root user with all capabilities dropped, `no-new-privileges` and a read-only root filesystem.
- It doesn't need the D-Bus socket or any device nodes.

## Docker configuration

| variable | default | |
| --- | --- | --- |
| `CARTHING_MAC` | (required) | Bluetooth address of the Car Thing |
| `RFCOMM_CHANNEL` | `1` | bridgething gateway channel |
| `GATEWAY_NAME` | `bt-gateway` | name reported to the device |
| `DATA_DIR` | `/data` | state, cache and host identity |
| `TZ` | `UTC` | timezone reported to the device |
| `RUST_LOG` | `info` | log filter |

## Building

```sh
docker build -t bt-gateway .
```

Both bridgething crates in `Cargo.toml` must use the same git revision. When updating them, refresh `Cargo.lock` and run `cargo test --locked` with CMake installed. For CMake 4, set `CMAKE_POLICY_VERSION_MINIMUM=3.5`.

### HACS development and releases

With Python 3.14 in a virtual environment, run `python -m pip install -r requirements-test.txt` and `python -m pytest -q`. The tests load the integration in Home Assistant Core and simulate Bluetooth and the companion's status stream.

Keep the package version in `Cargo.toml` and the integration version in `manifest.json` in sync. The HACS workflow builds for `aarch64-unknown-linux-musl`, packages with `python3 scripts/package.py` and smoke-tests the gateway on ARM64. Publish the inner `bridgething.zip` from the `hacs-arm64` artifact on the matching GitHub release, with a tag such as `v0.2.0`.

## License

MIT. bridgething itself is MIT-licensed by Joey Eamigh; this project isn't affiliated with it.

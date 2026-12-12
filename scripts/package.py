"""Build the HACS release ZIP from a locked ARM64 build, without local files."""

import json
import subprocess
import tomllib
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

component = Path("custom_components/bridgething")
target = "aarch64-unknown-linux-musl"
binary = Path("target", target, "release/bt-gateway")
version = tomllib.loads(Path("Cargo.toml").read_text())["package"]["version"]
if json.loads((component / "manifest.json").read_text())["version"] != version:
    raise SystemExit("Cargo.toml and manifest.json versions must match")

description = subprocess.check_output(["file", "-b", binary], text=True)
if "ARM aarch64" not in description or "statically linked" not in description:
    raise SystemExit(f"Expected a static ARM64 executable, found {description}")

# Include the license from the exact companion revision compiled by Cargo.
metadata = json.loads(
    subprocess.check_output(
        [
            "cargo",
            "metadata",
            "--locked",
            "--offline",
            "--format-version",
            "1",
            "--filter-platform",
            target,
        ]
    )
)
companion = next(
    p for p in metadata["packages"] if p["name"] == "bridgething-companion"
)
license_path = Path(companion["manifest_path"]).parents[2] / "LICENSE"

archive = Path("dist", json.loads(Path("hacs.json").read_text())["filename"])
archive.parent.mkdir(exist_ok=True)
with ZipFile(archive, "w", compression=ZIP_DEFLATED) as release:
    for pattern in ("*.py", "manifest.json", "translations/*.json", "brand/*.png"):
        for path in sorted(component.glob(pattern)):
            release.write(path, path.relative_to(component))
    release.write(binary, "bt-gateway")
    release.write("LICENSE")
    release.write(license_path, "LICENSE.bridgething")
print(f"Built {archive} for v{version}")

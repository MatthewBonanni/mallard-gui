"""The release's latest.json, which the desktop app's updater reads (src-tauri/src/update.rs): each platform's
bundle under the release's versioned download URL, with its signature (package.py's .sig files).

    python3 desktop/update_manifest.py TAG OWNER/REPO DIRECTORY

Writes DIRECTORY/latest.json; stdlib only, for the release job."""

import datetime
import json
import sys
from pathlib import Path

# The updater's target ({os}-{arch}, then -{bundle type}) and the bundle that serves it, by package.py's name.
PLATFORMS = {
    "darwin-aarch64": "macos-arm64.app.tar.gz",
    "linux-x86_64": "linux-x86_64.AppImage",
    "linux-x86_64-deb": "linux-x86_64.deb",
    "windows-x86_64": "windows-x86_64-setup.exe",
}


def manifest(tag: str, repo: str, directory: Path, date: datetime.datetime) -> dict[str, object]:
    version = tag.removeprefix("v")
    platforms = {}
    for target, suffix in PLATFORMS.items():
        name = f"Mallard-{version}-{suffix}"
        signature = directory / f"{name}.sig"
        if not (directory / name).is_file() or not signature.is_file():
            raise SystemExit(f"update_manifest: {name} or its .sig is missing from {directory}")
        platforms[target] = {
            "signature": signature.read_text(encoding="utf-8").strip(),
            "url": f"https://github.com/{repo}/releases/download/{tag}/{name}",
        }
    return {
        "version": version,
        "notes": f"https://github.com/{repo}/releases/tag/{tag}",
        "pub_date": date.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }


def main() -> None:
    tag, repo, directory = sys.argv[1], sys.argv[2], Path(sys.argv[3])
    data = manifest(tag, repo, directory, datetime.datetime.now(datetime.UTC))
    (directory / "latest.json").write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(data, indent=2))


if __name__ == "__main__":
    main()

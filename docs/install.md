# Installing mallard-gui

The [README](../README.md#install) has the download links and the one-line install commands. This page has
the rest. Each desktop bundle carries its own GUI server, so neither Python nor uv is needed.

## Packages

Every [release](https://github.com/MatthewBonanni/mallard-gui/releases) has these, each under a versioned name
(`Mallard-<version>-macos-arm64.dmg`) and a version-free name (`Mallard-macos-arm64.dmg`). The version-free
names are what `releases/latest/download/` links and the install commands use.

| System | Package | Install |
|---|---|---|
| macOS (Apple Silicon) | `Mallard-macos-arm64.dmg` | open it, drag Mallard to Applications |
| | `Mallard-macos-arm64.zip` | unzip, move `Mallard.app` to Applications |
| Linux (x86-64) | `Mallard-linux-x86_64.AppImage` | `chmod +x`, run it; needs FUSE 2 (`libfuse2`/`fuse2`) |
| | `Mallard-linux-x86_64.deb` | `sudo apt install ./Mallard-linux-x86_64.deb` |
| Windows (x86-64) | `Mallard-windows-x86_64-setup.exe` | run the installer |

Check a download against the release's `SHA256SUMS` in the directory holding both:
`sha256sum -c --ignore-missing SHA256SUMS` on Linux, `shasum -a 256 -c --ignore-missing SHA256SUMS` on macOS,
or compare `Get-FileHash <file>` with its line on Windows.

## Desktop app from a terminal

Each command downloads the latest app and checks it against `SHA256SUMS`.

macOS, into `/Applications`:

```sh
cd "$(mktemp -d)" && u=https://github.com/MatthewBonanni/mallard-gui/releases/latest/download &&
curl -fL --remote-name-all "$u/Mallard-macos-arm64.zip" "$u/SHA256SUMS" &&
grep ' Mallard-macos-arm64.zip$' SHA256SUMS | shasum -a 256 -c &&
ditto -x -k Mallard-macos-arm64.zip . && rm -rf /Applications/Mallard.app && mv Mallard.app /Applications/
```

Linux, as `~/.local/bin/Mallard.AppImage`:

```sh
cd "$(mktemp -d)" && u=https://github.com/MatthewBonanni/mallard-gui/releases/latest/download &&
curl -fL --remote-name-all "$u/Mallard-linux-x86_64.AppImage" "$u/SHA256SUMS" &&
grep ' Mallard-linux-x86_64.AppImage$' SHA256SUMS | sha256sum -c &&
install -Dm755 Mallard-linux-x86_64.AppImage ~/.local/bin/Mallard.AppImage
```

Windows (PowerShell), runs the installer:

```powershell
$ProgressPreference = "SilentlyContinue"; $u = "https://github.com/MatthewBonanni/mallard-gui/releases/latest/download"; $d = New-Item -ItemType Directory "$env:TEMP\mallard-$(Get-Random)"
Invoke-WebRequest -UseBasicParsing "$u/Mallard-windows-x86_64-setup.exe" -OutFile "$d\setup.exe"
Invoke-WebRequest -UseBasicParsing "$u/SHA256SUMS" -OutFile "$d\SHA256SUMS"
$sum = Select-String " Mallard-windows-x86_64-setup.exe$" "$d\SHA256SUMS"
if ($sum -and (Get-FileHash "$d\setup.exe").Hash -eq $sum.Line.Split(" ")[0]) { Start-Process "$d\setup.exe" -Wait } else { throw "SHA256 mismatch" }
```

## First open of the unsigned app

The app is not notarized (macOS) or code-signed (Windows): both need paid developer programs.

- **macOS:** the app is ad-hoc signed. One downloaded in a browser is blocked on first open: open System
  Settings > Privacy & Security and click Open Anyway. The terminal install command does not hit this, since
  `curl` does not mark the download as quarantined; for an app that is already blocked,
  `xattr -dr com.apple.quarantine /Applications/Mallard.app` does the same as Open Anyway.
- **Windows:** SmartScreen may warn about the installer; click More info > Run anyway.

## Updates

The GUI checks for a new release once a day, quietly, and offers **Restart to Update** when it finds one;
otherwise the update installs the next time the GUI starts. Mallard › Check for Updates… (or the About box, or
Settings › Updates) checks now; Settings › Updates › Automatic turns the daily check off.

- `uv tool install mallard-gui` and `uv tool install "mallard-solver[gui]"` update with `uv tool upgrade` of that
  tool (`uv tool upgrade mallard-gui` or `uv tool upgrade mallard-solver` by hand).
- The desktop app downloads the new app from the latest release, checks its signature and replaces itself as it
  quits.
- A source checkout or an editable install is a development build and never updates itself.

A run started from the GUI keeps running through an update and a restart.

## Mallard

The GUI drives a `mallard` build. It uses the first it finds: `--mallard PATH`, Settings > Mallard, `$MALLARD`,
then `PATH`. Install Mallard from its
[installation guide](https://matthewbonanni.github.io/mallard/docs/installation/) (container, Spack or from
source). The Remotes page can install Mallard on a remote machine for you (see the
[guide](guide.md#run-on-a-remote)).

Mallard runs on Linux and macOS. On Windows, the app runs simulations only on a remote machine with a supported
operating system; local runs are not supported.

## Browser mode

The same GUI served to a browser, for remote or headless machines and for development. It installs the GUI
server only and needs Python 3.12 or newer and [uv](https://docs.astral.sh/uv/getting-started/installation/).

```bash
uv tool install mallard-gui
mallard-gui path/to/case            # opens a browser
```

On a machine reached over SSH, start the server there and forward its port here:

```bash
mallard-gui path/to/case --no-browser --port 8080   # there
ssh -L 8080:127.0.0.1:8080 host                     # here, then open the URL the server printed
```

## Building the desktop app from source

Needs [uv](https://docs.astral.sh/uv/getting-started/installation/), Rust,
`cargo install tauri-cli --version "^2"` and, on Linux, [Tauri's packages](https://v2.tauri.app/start/prerequisites/).

```bash
uv run --group bundle desktop/package.py   # this system's bundles and SHA256SUMS in desktop/dist/
```

Shell-only builds, signing and development: [design notes](design.md).

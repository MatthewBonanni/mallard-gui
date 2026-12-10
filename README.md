# mallard-gui

- A desktop and browser GUI for the [Mallard](https://github.com/MatthewBonanni/mallard) compressible-flow solver.

| | |
|---|---|
| ![Case view](docs/images/case-preview.png) | ![Case setup](docs/images/case-setup.png) |
| Case view | Case setup |
| ![Run dialog](docs/images/run-dialog.png) | ![Results](docs/images/results.png) |
| Run dialog | Results |

## Install

**Download the app:** [macOS (Apple Silicon)](https://github.com/MatthewBonanni/mallard-gui/releases/latest/download/Mallard-macos-arm64.dmg) ·
[Linux (x86-64)](https://github.com/MatthewBonanni/mallard-gui/releases/latest/download/Mallard-linux-x86_64.AppImage) ·
[Windows (x86-64)](https://github.com/MatthewBonanni/mallard-gui/releases/latest/download/Mallard-windows-x86_64-setup.exe)[^windows]

**Or install from a terminal** (downloads the latest app and checks it against `SHA256SUMS`):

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

The app drives a `mallard` install: see Mallard's [installation guide](https://matthewbonanni.github.io/mallard/docs/installation/).
It can also install Mallard on a remote machine for you (Remotes page).
The same GUI runs in a browser too, for headless machines: [browser mode](docs/install.md#browser-mode).
Other packages (`.deb`, `.zip`), first-open steps for the unsigned app and building from source: [installation docs](docs/install.md).

[^windows]: On Windows, the app runs simulations only on a remote machine with a supported operating system; local runs are not supported.

## What it does

- Case setup: case tree, property inspector with units and presets, `input.toml` editor, `mallard check` on every edit
- Case view: mesh, boundaries, regions and probes with drag handles; boundary, initial-state and mesh-quality overlays
- Runs: cost and memory estimate before launch; live plots, health alerts, Stop, Checkpoint and live key changes
- Results: snapshots viewed where the run is, probes and lines over time, statistics, animations, Open in ParaView
- Analysis: signal statistics and spectra, force coefficients, line and wall extracts, run comparison
- Remotes: SSH (Slurm, PBS, LSF) and Kubernetes, Mallard installs, verified transfers, runs launched, continued or moved there
- No solver logic of its own: keys, defaults, diagnostics and run data come from the `mallard` command line

## Docs

- [Installation](docs/install.md): every package, first open, browser mode, building from source
- [User guide](docs/guide.md): set up, check, run, monitor, results, ParaView, settings
- [Design notes](docs/design.md): desktop shell, interface to Mallard, development

## License

- [Apache-2.0](LICENSE)

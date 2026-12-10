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

The app isn't signed by Apple or Microsoft, so the first open shows a warning:
on macOS, open System Settings → Privacy & Security and click **Open Anyway**;
on Windows, click **More info → Run anyway**. ([Details](docs/install.md#first-open-of-the-unsigned-app))

**Or install from a terminal** with [uv](https://docs.astral.sh/uv/getting-started/installation/), on any OS:

```sh
uv tool install mallard-gui
mallard-gui            # opens the GUI in your browser
```

The app drives a `mallard` install: see Mallard's [installation guide](https://matthewbonanni.github.io/mallard/docs/installation/).
It can also install Mallard on a remote machine for you (Remotes page).
On a remote or headless machine: [browser mode](docs/install.md#browser-mode).
Installing the desktop app from a terminal, other packages (`.deb`, `.zip`), first-open steps for the unsigned app and building from source: [installation docs](docs/install.md).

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

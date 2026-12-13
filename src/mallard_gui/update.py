"""Updates: whether PyPI has a newer mallard-gui, and installing it the way this GUI was installed.

- `uv tool install mallard-gui` (or `"mallard-solver[gui]"`): `uv tool upgrade` of that tool as the GUI next starts
  (cli.py), before it imports the rest of itself, or on Restart to Update. Never under a running server: it
  imports modules as it needs them, which would then come from two versions.
- The desktop app's frozen server: the shell's updater replaces the whole app (desktop/src-tauri); this module
  keeps its check times only.
- A checkout or an editable install is a development build and never updates. Any other install is told the
  command and left as it is.

The check at launch is at most once a day and quiet when it fails; `$updates.automatic` in settings.toml turns
the automatic check and install off."""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from importlib import metadata
from pathlib import Path
from typing import Any, Final, Protocol
from urllib.request import Request, urlopen

from . import __version__
from .config import config_dir
from .settings import Settings
from .tomlio import dumps_sorted, read_toml, write_atomic

PACKAGE = "mallard-gui"
INDEX = "https://pypi.org/pypi/{}/json"
INTERVAL = 24 * 3600.0
TIMEOUT = 10.0
UPGRADE_TIMEOUT = 900.0
STATE_SCHEMA = "mallard-gui-updates"
RELEASE = re.compile(r"v?(\d+(?:\.\d+)*)")
# The requirement of a uv tool installed from somewhere other than the index (uv-receipt.toml).
SOURCES = ("directory", "editable", "path", "git", "url")
NOT_INSTALLED: Final = {"not": "installed"}  # detect's direct_url for a GUI run from a source tree


def _release(version: str) -> tuple[int, ...]:
    parts = [int(p) for p in version.split(".")]
    while len(parts) > 1 and parts[-1] == 0:
        parts.pop()
    return tuple(parts)


def newer(candidate: str, current: str) -> bool:
    """Whether `candidate`, a final release, comes after `current`. Pre-releases and development versions are
    never offered; a current one is older than its own release."""
    m = RELEASE.fullmatch(candidate.strip())
    if m is None:
        return False
    c = RELEASE.match(current.strip())
    if c is None:
        return True
    cand, base = _release(m.group(1)), _release(c.group(1))
    return cand > base or (cand == base and c.end() < len(current.strip()))


@dataclass(frozen=True)
class Channel:
    """How the GUI was installed: "uv" (a uv tool, `package` its requirement), "desktop", "development" or
    "other"."""

    kind: str
    package: str = PACKAGE

    @property
    def command(self) -> str:
        if self.kind == "uv":
            return f"uv tool upgrade {self.package}"
        if self.kind == "other":
            return f"uv pip install --upgrade --python {sys.executable} {PACKAGE}"
        return ""


def _direct_url() -> dict[str, Any] | None:
    """The install's direct_url.json (PEP 610): None from an index, NOT_INSTALLED without an installed GUI."""
    try:
        text = metadata.distribution(PACKAGE).read_text("direct_url.json")
    except metadata.PackageNotFoundError:
        return NOT_INSTALLED
    try:
        data = json.loads(text) if text else None
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def detect(
    prefix: Path | None = None, frozen: bool | None = None, direct_url: dict[str, Any] | bool | None = False
) -> Channel:
    """The channel of the running GUI; the arguments stand in for sys.prefix, sys.frozen and the install's
    direct_url.json."""
    if frozen if frozen is not None else bool(getattr(sys, "frozen", False)):
        return Channel("desktop")
    source = _direct_url() if direct_url is False else direct_url
    if source is NOT_INSTALLED or (isinstance(source, dict) and ("dir_info" in source or "vcs_info" in source)):
        return Channel("development")
    try:
        receipt = read_toml(Path(prefix or sys.prefix) / "uv-receipt.toml")
        first = receipt["tool"]["requirements"][0]
        name = str(first["name"])
    except (OSError, ValueError, KeyError, IndexError, TypeError):
        return Channel("other")
    if any(k in first for k in SOURCES):
        return Channel("development")
    return Channel("uv", name)


class Index(Protocol):
    def latest(self, name: str) -> str: ...


class PyPI:
    """PyPI's JSON API: the latest release a plain install would take."""

    def __init__(self, url: str = INDEX) -> None:
        self.url = url

    def latest(self, name: str) -> str:
        request = Request(self.url.format(name), headers={"Accept": "application/json", "User-Agent": f"{PACKAGE}"})
        with urlopen(request, timeout=TIMEOUT) as response:
            data = json.load(response)
        try:
            return str(data["info"]["version"])
        except (KeyError, TypeError):
            raise ValueError("the index's answer has no version") from None


def find_uv() -> str | None:
    """uv: the one that runs this GUI ($UV), on PATH, or where its installers put it."""
    candidates = [os.environ.get("UV", ""), shutil.which("uv") or ""]
    home = Path.home()
    candidates += [str(home / ".local" / "bin" / "uv"), str(home / ".cargo" / "bin" / "uv")]
    candidates += ["/opt/homebrew/bin/uv", "/usr/local/bin/uv"]
    return next((c for c in candidates if c and Path(c).is_file() and os.access(c, os.X_OK)), None)


def installed_version() -> str:
    """The version on disk, which a finished upgrade has changed under the running one."""
    try:
        return metadata.version(PACKAGE)
    except metadata.PackageNotFoundError:
        return __version__


@dataclass(frozen=True)
class Status:
    """A check's or an install's outcome: "current", "available", "installed", "development", "desktop" or
    "error". `show`: worth telling the user (a launch check says nothing unless there is an update)."""

    kind: str
    version: str = ""
    message: str = ""
    show: bool = True
    can_install: bool = False
    command: str = ""


class Updater:
    def __init__(
        self,
        settings: Settings,
        channel: Channel | None = None,
        index: Index | None = None,
        state_path: Path | None = None,
        current: str = __version__,
        clock: Callable[[], float] = time.time,
        installed: Callable[[], str] | None = None,
    ) -> None:
        self.settings = settings
        self.channel = channel or detect()
        self.index: Index = index or PyPI()
        self.state_path = state_path or config_dir() / "updates.toml"
        self.current = current
        self.clock = clock
        self.installed = installed or (lambda: current if self.channel.kind != "uv" else installed_version())
        self.runner: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
        self.uv = find_uv()

    @property
    def automatic(self) -> bool:
        return bool(self.settings.get("updates", "automatic"))

    # What the last check found (updates.toml): when, the latest release, and whether the user asked for it

    def _state(self) -> dict[str, Any]:
        try:
            return read_toml(self.state_path) if self.state_path.is_file() else {}
        except (OSError, ValueError):
            return {}

    def record(self, latest: str, requested: bool = False) -> None:
        state = self._state()
        if latest != state.get("latest"):
            state.pop("requested", None)
        state |= {"schema": STATE_SCHEMA, "checked": self.clock(), "latest": latest}
        if requested:
            state["requested"] = True
            state.pop("failed", None)
        self._write(state)

    def _write(self, state: dict[str, Any]) -> None:
        with contextlib.suppress(OSError):  # a read-only config directory checks again next launch
            write_atomic(self.state_path, dumps_sorted(state, header=("Written by mallard-gui: its update checks.",)))

    def last_checked(self) -> float | None:
        checked = self._state().get("checked")
        return float(checked) if isinstance(checked, int | float) else None

    def due(self) -> bool:
        """Whether the automatic check runs now: on, for a channel that updates, and a day since the last one."""
        if not self.automatic or self.channel.kind not in ("uv", "desktop"):
            return False
        checked = self.last_checked()
        return checked is None or self.clock() - checked >= INTERVAL

    def pending(self) -> str:
        """The release to install as the GUI next starts: newer than the one installed, automatic or asked for,
        and not already failed."""
        state = self._state()
        latest = str(state.get("latest", ""))
        if self.channel.kind != "uv" or not newer(latest, self.installed()) or state.get("failed") == latest:
            return ""
        return latest if self.automatic or state.get("requested") else ""

    # Checking

    def check(self, manual: bool) -> Status:
        kind, command = self.channel.kind, self.channel.command
        if kind == "development":
            return Status(
                "development",
                self.current,
                f"Mallard GUI {self.current} is a development build: it updates with its checkout.",
                show=manual,
            )
        if kind == "desktop":
            return Status("desktop", self.current, "The desktop app updates itself.", show=False)
        try:
            latest = self.index.latest(PACKAGE)
        except (OSError, ValueError) as e:
            return Status("error", message=f"Could not check for updates: {_reason(e)}.", show=manual, command=command)
        self.record(latest, requested=manual)
        if not newer(latest, self.current):
            return Status("current", self.current, f"Mallard GUI {self.current} is up to date.", show=manual)
        if kind != "uv":
            return Status(
                "available",
                latest,
                f"Mallard GUI {latest} is available. This install does not update itself.",
                command=command,
            )
        if not newer(latest, self.installed()):
            return Status(
                "installed", latest, f"Mallard GUI {latest} is installed: restart to finish.", can_install=True
            )
        return Status(
            "available",
            latest,
            f"Updating to Mallard GUI {latest}… it installs the next time Mallard GUI starts; restart to finish now.",
            can_install=True,
            command=command,
        )

    # Installing

    def install(self) -> Status:
        """`uv tool upgrade` now, for Restart to Update; the running server goes on as it was until it stops."""
        command = self.channel.command
        if self.channel.kind != "uv":
            return Status("error", message="This install does not update itself.", command=command)
        if not self.uv:
            return Status("error", message="uv was not found.", command=command)
        try:
            done = self.runner(
                [self.uv, "tool", "upgrade", self.channel.package],
                capture_output=True,
                text=True,
                timeout=UPGRADE_TIMEOUT,
                stdin=subprocess.DEVNULL,
            )
        except (OSError, subprocess.SubprocessError) as e:
            return Status("error", message=f"The update failed: {_reason(e)}", command=command)
        if done.returncode:
            lines = (done.stderr or done.stdout or "").strip().splitlines()
            why = lines[-1] if lines else f"exit {done.returncode}"
            return Status("error", message=f"The update failed: {why}", command=command)
        version = self.installed()
        if not newer(version, self.current):
            return Status(
                "error",
                message=f"uv left Mallard GUI at {version}.",
                command=command,
            )
        return Status("installed", version, f"Mallard GUI {version} is installed: restart to finish.")

    def failed(self, version: str) -> None:
        """The launch's install of `version` failed: not tried again at launch until a check the user asks for."""
        state = self._state()
        if state.get("latest") == version:
            state["failed"] = version
            state.pop("requested", None)
            self._write(state)


def _reason(e: BaseException) -> str:
    reason = getattr(e, "reason", None)
    return str(reason or e) or type(e).__name__

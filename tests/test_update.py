"""Updates: which releases are newer, how the GUI was installed, the Settings switch, the once-a-day check,
and an index that cannot be reached. A fake index stands in for PyPI and a fake runner for uv."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

from mallard_gui import update
from mallard_gui.settings import Settings
from mallard_gui.update import Channel, Updater, detect, newer


class FakeIndex:
    def __init__(self, latest: str = "", error: Exception | None = None) -> None:
        self.latest_version, self.error, self.asked = latest, error, 0

    def latest(self, name: str) -> str:
        self.asked += 1
        assert name == "mallard-gui"
        if self.error:
            raise self.error
        return self.latest_version


class Clock:
    def __init__(self) -> None:
        self.now = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


def updater(
    tmp_path: Path, index: FakeIndex, channel: Channel | None = None, automatic: bool = True, current: str = "0.2.1"
) -> tuple[Updater, Clock]:
    settings = Settings(tmp_path / "settings.toml")
    if not automatic:
        settings.set("updates", "automatic", False)
    clock = Clock()
    u = Updater(
        settings,
        channel or Channel("uv", "mallard-gui"),
        index,
        state_path=tmp_path / "updates.toml",
        current=current,
        clock=clock,
        installed=lambda: current,
    )
    return u, clock


@pytest.mark.parametrize(
    ("candidate", "current", "want"),
    [
        ("0.2.2", "0.2.1", True),
        ("0.10.0", "0.9.9", True),  # numbers, not text
        ("1.0", "0.99.99", True),
        ("0.2.1", "0.2.1", False),
        ("0.2.1.0", "0.2.1", False),  # trailing zeros are the same release
        ("0.2.0", "0.2.1", False),
        ("0.3.0rc1", "0.2.1", False),  # pre-releases are never offered
        ("0.3.0.dev2", "0.2.1", False),
        ("v0.3.0", "0.2.1", True),
        ("garbage", "0.2.1", False),
        ("0.2.1", "0.2.1rc1", True),  # the release after its own candidate
        ("0.2.1", "0.2.1.dev3+g1234", True),
        ("0.2.0", "0.2.1.dev3", False),
    ],
)
def test_only_a_later_release_is_newer(candidate: str, current: str, want: bool) -> None:
    assert newer(candidate, current) is want


def receipt(prefix: Path, requirement: str) -> Path:
    prefix.mkdir(parents=True, exist_ok=True)
    (prefix / "uv-receipt.toml").write_text(f"[tool]\nrequirements = [{requirement}]\n")
    return prefix


def test_the_channel_is_how_the_gui_was_installed(tmp_path: Path) -> None:
    from_pypi = receipt(tmp_path / "a", '{ name = "mallard-gui" }')
    assert detect(from_pypi, frozen=False, direct_url=None) == Channel("uv", "mallard-gui")
    extra = receipt(tmp_path / "b", '{ name = "mallard-solver", extras = ["gui"] }')
    assert detect(extra, frozen=False, direct_url=None) == Channel("uv", "mallard-solver")
    assert detect(extra, frozen=False, direct_url=None).command == "uv tool upgrade mallard-solver"
    checkout = receipt(tmp_path / "c", '{ name = "mallard-gui", directory = "/src/mallard-gui" }')
    assert detect(checkout, frozen=False, direct_url=None).kind == "development"
    editable = receipt(tmp_path / "d", '{ name = "mallard-gui", editable = "/src/mallard-gui" }')
    assert detect(editable, frozen=False, direct_url=None).kind == "development"
    git = receipt(tmp_path / "e", '{ name = "mallard-gui", git = "https://example.invalid/m.git" }')
    assert detect(git, frozen=False, direct_url=None).kind == "development"
    venv = tmp_path / "venv"
    venv.mkdir()
    assert detect(venv, frozen=False, direct_url={"url": "file:///src", "dir_info": {"editable": True}}).kind == (
        "development"
    )
    assert detect(venv, frozen=False, direct_url=None).kind == "other"
    assert detect(venv, frozen=False, direct_url=update.NOT_INSTALLED).kind == "development"  # a source tree
    assert detect(venv, frozen=True, direct_url=None).kind == "desktop"
    assert detect(tmp_path / "missing", frozen=False, direct_url=None).kind == "other"
    broken = tmp_path / "f"
    broken.mkdir()
    (broken / "uv-receipt.toml").write_text("requirements = = 1")
    assert detect(broken, frozen=False, direct_url=None).kind == "other"


def test_a_newer_release_is_found_and_installed_with_uv(tmp_path: Path) -> None:
    index = FakeIndex("0.3.0")
    u, _ = updater(tmp_path, index)
    status = u.check(manual=False)
    assert (status.kind, status.version) == ("available", "0.3.0")
    assert u.pending() == "0.3.0"
    calls: list[list[str]] = []

    def run(cmd: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "Updated mallard-gui v0.2.1 -> v0.3.0\n", "")

    u.runner = run
    u.uv = "/bin/uv"
    u.installed = lambda: "0.3.0"
    assert u.install().kind == "installed"
    assert calls == [["/bin/uv", "tool", "upgrade", "mallard-gui"]]


def test_up_to_date_says_the_version(tmp_path: Path) -> None:
    u, _ = updater(tmp_path, FakeIndex("0.2.1"))
    status = u.check(manual=True)
    assert status.kind == "current" and "0.2.1" in status.message
    assert u.pending() == ""


def test_the_launch_check_runs_at_most_once_a_day(tmp_path: Path) -> None:
    index = FakeIndex("0.2.1")
    u, clock = updater(tmp_path, index)
    assert u.due()
    u.check(manual=False)
    assert not u.due()
    clock.now += 23 * 3600
    assert not u.due()
    clock.now += 3600
    assert u.due()
    assert u.last_checked() == clock.now - 24 * 3600


def test_turning_updates_off_stops_the_automatic_check_and_install(tmp_path: Path) -> None:
    index = FakeIndex("0.3.0")
    u, _ = updater(tmp_path, index, automatic=False)
    assert not u.due()
    u.record("0.3.0")  # found before they were turned off: not installed
    assert u.pending() == ""
    status = u.check(manual=True)  # a check the user asks for still runs
    assert status.kind == "available" and index.asked == 1
    assert u.pending() == "0.3.0"  # and, asked for, installs as the GUI next starts


def test_settings_keep_the_switch(tmp_path: Path) -> None:
    s = Settings(tmp_path / "settings.toml")
    assert s.get("updates", "automatic") is True
    s.set("updates", "automatic", False)
    assert Settings(tmp_path / "settings.toml").get("updates", "automatic") is False
    assert "[updates]" in (tmp_path / "settings.toml").read_text()


def test_an_unreachable_index_is_quiet_at_launch_and_explained_on_request(tmp_path: Path) -> None:
    index = FakeIndex(error=OSError("nodename nor servname provided"))
    u, _ = updater(tmp_path, index)
    quiet = u.check(manual=False)
    assert quiet.kind == "error" and not quiet.show
    assert u.due()  # a failed check is tried again next launch
    loud = u.check(manual=True)
    assert loud.kind == "error" and loud.show and "nodename" in loud.message
    assert loud.command == "uv tool upgrade mallard-gui"


def test_a_failed_upgrade_names_the_command(tmp_path: Path) -> None:
    u, _ = updater(tmp_path, FakeIndex("0.3.0"))
    u.check(manual=False)
    u.uv = "/bin/uv"
    u.runner = lambda cmd, **_: subprocess.CompletedProcess(cmd, 2, "", "error: Failed to fetch\n")
    status = u.install()
    assert status.kind == "error" and "Failed to fetch" in status.message
    assert status.command == "uv tool upgrade mallard-gui"
    u.uv = None
    assert "uv was not found" in u.install().message and u.install().command == "uv tool upgrade mallard-gui"
    assert u.pending() == "0.3.0"
    u.failed("0.3.0")  # a failed install at launch is not retried every launch
    assert u.pending() == ""
    u.check(manual=True)  # until the user checks again
    assert u.pending() == "0.3.0"


def test_development_builds_never_update(tmp_path: Path) -> None:
    index = FakeIndex("9.9.9")
    u, _ = updater(tmp_path, index, channel=Channel("development"))
    assert not u.due()
    status = u.check(manual=True)
    assert status.kind == "development" and "development build" in status.message
    assert index.asked == 0
    u.record("9.9.9")
    assert u.pending() == ""


def test_an_install_elsewhere_is_told_the_command_and_never_changed(tmp_path: Path) -> None:
    u, _ = updater(tmp_path, FakeIndex("0.3.0"), channel=Channel("other"))
    assert not u.due()
    status = u.check(manual=True)
    assert status.kind == "available" and status.command.startswith("uv pip install") and not status.can_install
    assert u.pending() == ""


def test_pypi_reads_the_latest_release(tmp_path: Path) -> None:
    page = tmp_path / "mallard-gui.json"
    page.write_text(json.dumps({"info": {"version": "0.3.0"}}))
    assert update.PyPI(tmp_path.as_uri() + "/{}.json").latest("mallard-gui") == "0.3.0"
    page.write_text("{}")
    with pytest.raises(ValueError):
        update.PyPI(tmp_path.as_uri() + "/{}.json").latest("mallard-gui")

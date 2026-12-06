"""The Run dialog launches a new run on a remote: the case's input and mesh are staged in the remote's run root, the
job is submitted to its scheduler, and the run is followed on the Runs page as a local one is."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mallard_gui.backends.ssh import JOB_SCRIPT
from mallard_gui.config import Install, Remote, RemoteStore

from .test_remotes import stub
from .test_ui import pw  # noqa: F401  (fixture)
from .ui.world import make_world, serve

pytestmark = pytest.mark.ui
pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def world(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, dict[str, str]]:
    root = tmp_path_factory.mktemp("remote-launch")
    _, env = make_world(root)
    stub(root / "bin" / "sbatch", "echo 4300")
    store = RemoteStore(root / "config" / "remotes.toml")
    hpc = store.remotes["hpc"]
    store.update(
        "hpc", Remote("hpc", "hpc", installs=hpc.installs, storage={"run_root": str(root / "homes" / "hpc" / "runs")})
    )
    store.add(Remote("bare", "bare", installs=[Install("/m")]))
    store.save()
    return root, env


@pytest.fixture(scope="module")
def page(pw: Any, world: tuple[Path, dict[str, str]]) -> Iterator[Any]:  # noqa: F811
    root, env = world
    with serve(root / "case", env) as url:
        browser = pw.chromium.launch(channel="chrome")
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(url)
        pg.wait_for_selector(".tree-row", timeout=30_000)
        yield pg
        browser.close()


def test_the_run_dialog_launches_on_a_remote_and_follows_the_run(page: Any, world: tuple[Path, Any]) -> None:
    root, _ = world
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    pg.click(".runbtn")
    where = pg.locator(".su-dialog select[aria-label='where']")
    where.wait_for()
    options = where.locator("option")
    assert [o.strip() for o in options.all_inner_texts()] == [
        "this machine (local)",
        "bare (Slurm): no run root: set one in Remotes",
        "hpc (Slurm)",
        "lab (Kubernetes)",
    ]
    assert options.nth(1).is_disabled() and not options.nth(2).is_disabled()
    where.select_option("hpc")
    pg.locator(".su-dialog input[aria-label='ranks']").fill("4")
    pg.locator(".su-dialog input[aria-label='ranks']").press("Tab")
    launch = pg.get_by_role("button", name="Launch on hpc, 4 ranks", exact=True)
    launch.wait_for()
    pg.wait_for_selector(".su-launch-btn:enabled")
    launch.click()
    row = pg.locator(".panel:has(> .panel-head > span:text-is('Runs')) .run-row", has_text="hpc")
    row.wait_for(timeout=20_000)
    name = row.locator("span").nth(1).inner_text().strip()
    run_dir = root / "homes" / "hpc" / "runs" / name
    assert (run_dir / "cylinder.msh").read_bytes() == (root / "case" / "cylinder.msh").read_bytes()
    assert "#SBATCH --ntasks=4" in (run_dir / JOB_SCRIPT).read_text()
    assert pg.locator(".su-dialog").count() == 0
    job = pg.locator(".prow:visible", has=pg.locator("text=job")).first
    assert job.inner_text().split("\n")[-1].strip() == "hpc · job 4300"

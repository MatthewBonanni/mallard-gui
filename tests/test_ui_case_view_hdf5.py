"""A Mallard build with HDF5 writes the case view as `case.vtkhdf`: the first check fills the case tree and draws
the view from it, as from a build's `case.vtm`."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from .test_ui import pw  # noqa: F401  (fixture)
from .ui.world import make_world, serve

pytestmark = pytest.mark.ui
pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def page(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:  # noqa: F811
    project, env = make_world(tmp_path_factory.mktemp("hdf5-view"), runs=False)
    with serve(project, env, check="cylinder_hdf5_check.json") as url:
        browser = pw.chromium.launch(channel="chrome")
        pg = browser.new_page(viewport={"width": 1440, "height": 900})
        pg.goto(url)
        pg.click(".rail button[aria-label='Case setup']")
        yield pg
        browser.close()


def test_an_hdf5_builds_first_check_fills_the_case_tree_and_view(page: Any) -> None:
    pg = page
    tree = pg.locator(".tree-row:visible")
    tree.filter(has_text="farfield").first.wait_for(timeout=30_000)
    labels = [t.strip() for t in tree.all_inner_texts()]
    assert {"cylinder", "farfield", "near_wake", "wake_point", "wake_arc", "wall"} <= {
        line.strip() for t in labels for line in t.splitlines()
    }, labels
    pg.wait_for_selector(".viewport canvas", state="visible", timeout=30_000)
    assert pg.locator(".viewport .empty:visible").count() == 0

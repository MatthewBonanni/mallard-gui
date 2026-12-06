"""An entry of [[write_data]] does not lead with the blank, undescribed `type` row Mallard's catalog lists for it
(the probe path's lookup of the old top-level form): a catalog that describes most keys of the table leaves such a
key out."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .test_ui import open_app, pw  # noqa: F401  (fixtures)
from .ui.world import make_world, serve

pytestmark = pytest.mark.ui
pytest.importorskip("playwright.sync_api")

GENERAL = json.loads((Path(__file__).parent / "fixtures" / "general_keys.json").read_text())["keys"]
KEYS = {
    **{k: {**v, "description": k} for k, v in GENERAL.items() if k.rpartition(".")[0] == "write_data"},
    "write_data.type": {"dims": [2, 3], "case": True},
}


@pytest.fixture(scope="module")
def page(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:  # noqa: F811
    project, env = make_world(tmp_path_factory.mktemp("undocumented"), runs=False)
    with serve(project, {**env, "MALLARD_GUI_TEST_KEYS": json.dumps(KEYS)}) as url:
        browser, pg = open_app(pw, "chromium", url)
        yield pg
        browser.close()


def test_a_write_data_entry_shows_no_undescribed_type_row(page: Any) -> None:
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    pg.locator(".case-tree .tree-row", has=pg.locator(".tlabel:text-is('near_wake')")).filter(
        has_text="write_data"
    ).first.click()
    group = pg.locator(".pgroup").first
    group.locator(".plabel", has_text="prefix").wait_for()
    labels = [t.replace("​", "").strip() for t in group.locator(".plabel").all_inner_texts()]
    assert "type" not in labels and "fields" in labels, labels

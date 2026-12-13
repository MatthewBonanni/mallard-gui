"""Chemistry's switch in a real browser: it asks which reacting gas model first, and only that model's file next;
Cancel leaves chemistry off and the input as it was."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from .test_ui import open_app, pw  # noqa: F401  (fixtures)
from .ui.world import eventually, make_world, serve

pytestmark = pytest.mark.ui
pytest.importorskip("playwright.sync_api")


def toml(pg: Any) -> str:
    return str(pg.evaluate("() => window.trame.state.get('toml_text')"))


@pytest.fixture(scope="module")
def page(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:  # noqa: F811
    project, env = make_world(tmp_path_factory.mktemp("chemistry-model"), runs=False)
    (project / "h2o2.yaml").write_text("")
    with serve(project, {**env, "MALLARD_GUI_TEST_MODELS": "gas_models.json"}) as url:
        browser, pg = open_app(pw, "chromium", url)
        yield pg
        browser.close()


def test_chemistry_on_asks_for_the_model_then_its_file(page: Any) -> None:
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    pg.locator(".case-tree .tree-row", has_text="Chemistry").first.click()
    switch = pg.locator(".group-head .fswitch").first
    eventually(lambda: switch.get_attribute("aria-checked"), lambda v: v == "false")
    before = toml(pg)
    switch.click()
    models = pg.get_by_role("listbox", name="Chemistry model").get_by_role("option")
    models.first.wait_for()
    assert pg.locator(".path-picker").count() == 0
    assert [m.locator(".fm-title").inner_text() for m in models.all()] == [
        "Finite-rate chemistry",
        "Flamelet table (FPV)",
    ]
    assert "asks for physics.mechanism" in models.first.inner_text()

    pg.locator(".feature-off button", has_text="Cancel").click()
    pg.get_by_role("listbox", name="Chemistry model").wait_for(state="detached")
    assert toml(pg) == before and switch.get_attribute("aria-checked") == "false"

    switch.click()
    models.first.click()
    picker = pg.locator(".path-picker")
    picker.wait_for()
    assert "choose physics.mechanism" in picker.inner_text()
    picker.locator(".doc-entry", has_text="h2o2.yaml").click()
    eventually(lambda: toml(pg), lambda t: 'gas = "mixture"' in t and 'mechanism = "h2o2.yaml"' in t)
    eventually(lambda: switch.get_attribute("aria-checked"), lambda v: v == "true")

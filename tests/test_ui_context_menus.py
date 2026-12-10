"""Right-click menus beyond the lists' Delete: each offers actions the page already has elsewhere (a section's +,
a key's Reset, a run's head, a plot's export buttons), as they stand for what was clicked."""

from __future__ import annotations

import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from mallard_gui.input_doc import recovery_path

from .test_ui import open_app, pw  # noqa: F401  (fixtures)
from .ui.world import eventually, make_world, serve

pytestmark = pytest.mark.ui
MENU = ".ctx-menu"
ITEMS = f"{MENU} [role=menuitem]"
RUNS = ".panel:has(> .panel-head > span:text-is('Runs')) .run-row"


def edited(path: Path) -> dict[str, Any]:
    unsaved = recovery_path(path)
    return tomllib.loads((unsaved if unsaved.exists() else path).read_text())


@pytest.fixture(scope="module")
def world(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[tuple[Any, Path]]:  # noqa: F811
    root = tmp_path_factory.mktemp("menus")
    with serve(*make_world(root)) as url:
        browser, page = open_app(pw, "chromium", url)
        yield page, root / "case" / "input.toml"
        browser.close()


def open_menu(pg: Any, target: Any) -> list[str]:
    target.click(button="right")
    pg.wait_for_selector(MENU)
    return list(pg.locator(ITEMS).all_inner_texts())


def test_a_section_adds_its_entries_and_shows_itself_in_the_input(world: tuple[Any, Path]) -> None:
    pg, path = world
    pg.click(".rail button[aria-label='Case setup']")
    sponges = pg.locator(".case-tree .tree-row[data-key='section:sponges']")
    items = open_menu(pg, sponges)
    assert any(i.startswith("Add ") for i in items)
    pg.locator(ITEMS, has_text="Add ").first.click()
    eventually(lambda: len(edited(path).get("sponges", [])), lambda n: n == 1)
    run = pg.locator(".case-tree .tree-row[data-key='section:run']")
    assert "Show in input.toml" in open_menu(pg, run)
    pg.locator(ITEMS, has_text="Show in input.toml").click()
    eventually(lambda: pg.evaluate("trame.state.get('tab')"), lambda t: t == "toml")
    pg.evaluate("trame.state.set('tab', 'view')")


def test_a_set_key_resets_from_its_menu_and_a_field_keeps_the_browser_menu(world: tuple[Any, Path]) -> None:
    pg, path = world
    pg.click(".rail button[aria-label='Case setup']")
    pg.locator(".case-tree .tree-row[data-key='section:run']").click()
    row = pg.locator(".panel.right .prow.set", has=pg.locator(".plabel", has_text="t_stop"))
    prevented = "el => { const e = new MouseEvent('contextmenu', {bubbles: true, cancelable: true}); "
    prevented += "el.dispatchEvent(e); return e.defaultPrevented; }"
    assert not row.locator("input").first.evaluate(prevented)  # a text field: the browser's own menu
    items = open_menu(pg, row.locator(".plabel"))
    assert items == ["Show in input.toml", "Reset to the default"]
    pg.locator(ITEMS, has_text="Reset").click()
    eventually(lambda: "t_stop" in edited(path).get("run", {}), lambda present: not present)


def test_a_run_menu_offers_its_head_actions_as_they_stand(world: tuple[Any, Path]) -> None:
    pg, _ = world
    pg.click(".rail button[aria-label='Runs']")
    row = pg.locator(RUNS, has_text="box-1")
    items = open_menu(pg, row)
    assert [i.split("\n")[0] for i in items] == ["Continue", "Restart from ...", "Checkpoint", "Stop"]
    eventually(lambda: pg.evaluate("trame.state.get('run_sel')"), lambda r: r == "box-1")  # selected by it
    for name in ("checkpoint", "stop"):  # a finished run is not live
        item = pg.locator(f"{MENU} [data-id={name}]")
        assert item.get_attribute("aria-disabled") == "true" and "not live" in item.inner_text()
    pg.keyboard.press("Escape")


def test_a_chart_fits_and_exports_from_its_menu(world: tuple[Any, Path]) -> None:
    pg, path = world
    pg.click(".rail button[aria-label='Runs']")
    pg.locator(RUNS, has_text="input-1").click()
    chart = pg.locator(".runs-plots .m-chart").first
    pg.wait_for_function("document.querySelector('.runs-plots .m-chart svg') !== null", timeout=20_000)
    assert open_menu(pg, chart) == ["Fit\ndouble-click", "Export CSV", "Export image ..."]
    pg.locator(ITEMS, has_text="Export CSV").click()
    exports = path.parent / "exports" / "input-1"
    eventually(lambda: list(exports.glob("*.csv")) if exports.exists() else [], bool)

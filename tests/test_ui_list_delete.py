"""Lists select and delete alike (ui/menu.py, assets/menu.js): a click selects, Cmd/Ctrl-click toggles, Shift-click
extends from the anchor; a right click opens the menu with Delete counting what it deletes; Delete or Backspace
deletes the selection, but never while a field is being typed in."""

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
TREE = ".case-tree"
MENU = ".ctx-menu"


def edited(path: Path) -> dict[str, Any]:
    unsaved = recovery_path(path)
    return tomllib.loads((unsaved if unsaved.exists() else path).read_text())


@pytest.fixture
def world(pw: Any, tmp_path: Path) -> Iterator[tuple[Any, Path]]:  # noqa: F811
    with serve(*make_world(tmp_path, runs=False)) as url:
        browser, page = open_app(pw, "chromium", url)
        page.click(".rail button[aria-label='Case setup']")
        page.wait_for_selector(f"{TREE} .tree-row[data-key='el:probes[0]']")
        yield page, tmp_path / "case" / "input.toml"
        browser.close()


def row(pg: Any, key: str) -> Any:
    return pg.locator(f"{TREE} .tree-row[data-key='{key}']")


def selected(pg: Any) -> list[str]:
    return list(pg.evaluate("trame.state.get('tree_sel')"))


def probes(path: Path) -> list[str]:
    return [p["name"] for p in edited(path).get("probes", [])]


def test_click_cmd_and_shift_select_and_the_menu_deletes_them_as_one_undo_step(world: tuple[Any, Path]) -> None:
    pg, path = world
    row(pg, "el:probes[0]").click()
    eventually(lambda: selected(pg), lambda s: s == ["el:probes[0]"])
    row(pg, "el:probes[2]").click(modifiers=["ControlOrMeta"])
    eventually(lambda: sorted(selected(pg)), lambda s: s == ["el:probes[0]", "el:probes[2]"])
    row(pg, "el:probes[2]").click(modifiers=["ControlOrMeta"])  # toggles off
    eventually(lambda: selected(pg), lambda s: s == ["el:probes[0]"])
    row(pg, "el:probes[2]").click(modifiers=["Shift"])  # the range from the anchor
    eventually(lambda: sorted(selected(pg)), lambda s: s == ["el:probes[0]", "el:probes[1]", "el:probes[2]"])
    assert pg.locator(f"{TREE} .tree-row.sel").count() == 3
    assert pg.locator(f"{TREE} .tree-row[aria-selected='true']").count() == 3

    row(pg, "el:probes[1]").click(button="right")  # inside the selection: kept
    item = pg.locator(f"{MENU} [role=menuitem]", has_text="Delete")
    assert item.inner_text().startswith("Delete 3 probes")
    assert pg.locator(f"{MENU} [role=menuitem]", has_text="Duplicate").count() == 0  # one entry only
    assert len(selected(pg)) == 3
    item.click()
    eventually(lambda: probes(path), lambda p: p == [])
    assert pg.locator(MENU).count() == 0
    eventually(lambda: pg.evaluate("trame.state.get('doc_history')[0].label"), lambda t: t == "Deleted 3 probes")
    pg.locator("button[aria-label='Undo']").click()
    eventually(lambda: probes(path), lambda p: p == ["wake_point", "wake_arc", "wall"])  # one step brings all back


def test_right_click_outside_the_selection_selects_it_alone(world: tuple[Any, Path]) -> None:
    pg, _ = world
    row(pg, "el:probes[0]").click()
    row(pg, "el:probes[1]").click(modifiers=["ControlOrMeta"])
    row(pg, "el:probes[2]").click(button="right")
    eventually(lambda: selected(pg), lambda s: s == ["el:probes[2]"])
    pg.wait_for_selector(MENU)
    items = pg.locator(f"{MENU} [role=menuitem]").all_inner_texts()
    assert items[0] == "Duplicate" and items[-1].startswith("Delete wall")
    pg.keyboard.press("Escape")
    assert pg.locator(MENU).count() == 0
    assert pg.evaluate("document.activeElement.dataset.key") == "el:probes[2]"  # the focus back on the row


def test_a_section_cannot_be_deleted_and_the_menu_says_why(world: tuple[Any, Path]) -> None:
    pg, path = world
    before = path.read_text()
    row(pg, "section:probes").click(button="right")
    item = pg.locator(f"{MENU} [role=menuitem]", has_text="Delete")
    assert item.get_attribute("aria-disabled") == "true"
    assert "not entries" in item.inner_text()
    pg.keyboard.press("Escape")
    pg.keyboard.press("Delete")
    pg.wait_for_timeout(500)
    assert edited(path) == tomllib.loads(before)


def test_delete_and_backspace_delete_the_selection_but_not_while_typing(world: tuple[Any, Path]) -> None:
    pg, path = world
    row(pg, "el:probes[0]").click()
    pg.keyboard.press("Backspace")
    eventually(lambda: probes(path), lambda p: p == ["wake_arc", "wall"])
    row(pg, "el:probes[0]").click()  # wake_arc, and its properties with fields to type in
    field = pg.locator(".panel.right .prow input:visible").first
    field.click()
    pg.keyboard.press("End")
    pg.keyboard.press("Backspace")
    pg.keyboard.press("Delete")
    pg.keyboard.press("Enter")
    eventually(lambda: probes(path), lambda p: p == ["wake_ar", "wall"])  # the keys edited the name only
    row(pg, "el:probes[0]").focus()
    pg.keyboard.press("Escape")  # clears the selection: Delete then deletes nothing
    eventually(lambda: selected(pg), lambda s: s == [])
    pg.keyboard.press("Delete")
    pg.wait_for_timeout(500)
    assert probes(path) == ["wake_ar", "wall"]


def test_the_menu_opens_from_the_keyboard_and_moves_with_arrows(world: tuple[Any, Path]) -> None:
    pg, path = world
    row(pg, "el:probes[1]").click()
    pg.keyboard.press("Shift+F10")
    pg.wait_for_selector(MENU)
    assert pg.locator(MENU).get_attribute("role") == "menu"
    assert pg.evaluate("document.activeElement.textContent") == "Duplicate"
    pg.keyboard.press("ArrowDown")
    assert pg.evaluate("document.activeElement.textContent").startswith("Delete wake_arc")
    pg.keyboard.press("Enter")
    eventually(lambda: probes(path), lambda p: p == ["wake_point", "wall"])
    eventually(lambda: pg.evaluate("document.activeElement.closest('.case-tree') !== null"), bool)
    row(pg, "el:probes[0]").focus()
    pg.keyboard.press("ContextMenu")
    pg.wait_for_selector(MENU)
    pg.keyboard.press("Escape")
    assert pg.locator(MENU).count() == 0


def test_the_browser_menu_is_suppressed_on_items_only(world: tuple[Any, Path]) -> None:
    pg, _ = world
    prevented = """sel => { const e = new MouseEvent('contextmenu', {bubbles: true, cancelable: true});
      document.querySelector(sel).dispatchEvent(e); return e.defaultPrevented; }"""
    assert pg.evaluate(prevented, f"{TREE} .tree-row[data-key='el:probes[0]']")
    assert not pg.evaluate(prevented, ".panel-head")


def test_field_chips_select_and_remove_together(world: tuple[Any, Path]) -> None:
    pg, path = world
    row(pg, "el:write_data[0]").click()
    chips = pg.locator(".fchips .fchip")
    eventually(lambda: chips.count(), lambda n: n == 4)
    chips.nth(0).click()
    chips.nth(2).click(modifiers=["Shift"])
    eventually(lambda: pg.locator(".fchips .fchip.sel").count(), lambda n: n == 3)
    chips.nth(1).click(button="right")
    item = pg.locator(f"{MENU} [role=menuitem]", has_text="Remove")
    assert item.inner_text().startswith("Remove 3 fields")
    item.click()
    eventually(lambda: edited(path)["write_data"][0]["fields"], lambda f: f == ["P"])


def test_remotes_select_and_remove_together_with_the_delete_key(world: tuple[Any, Path]) -> None:
    pg, path = world
    remotes = path.parent.parent / "config" / "remotes.toml"
    pg.click(".rail button[aria-label='Remotes']")
    rows = pg.locator(".rm-row")
    eventually(lambda: rows.count(), lambda n: n == 2)
    rows.nth(0).click()
    rows.nth(1).click(modifiers=["ControlOrMeta"])
    rows.nth(1).click(button="right")
    pg.wait_for_selector(MENU)
    assert pg.locator(f"{MENU} [role=menuitem]").all_inner_texts()[-1].startswith("Remove 2 remotes")
    pg.keyboard.press("Escape")
    pg.keyboard.press("Delete")
    eventually(lambda: tomllib.loads(remotes.read_text()).get("remotes", {}), lambda r: r == {})


@pytest.mark.parametrize("engine", ["webkit", "native"])
def test_the_desktop_engine_opens_the_menu_on_a_right_click(pw: Any, tmp_path: Path, engine: str) -> None:  # noqa: F811
    """WebKit (the desktop app's WKWebView), as a browser and as the app styles it: the right click reaches the
    page and opens this menu, not the web view's."""
    with serve(*make_world(tmp_path, runs=False)) as url:
        browser, pg = open_app(pw, engine, url)
        try:
            pg.click(".rail button[aria-label='Case setup']")
            target = row(pg, "el:probes[0]")
            target.click(button="right")
            pg.wait_for_selector(MENU)
            assert pg.locator(f"{MENU} [role=menuitem]").all_inner_texts()[-1].startswith("Delete wake_point")
            pg.keyboard.press("Escape")
            assert pg.locator(MENU).count() == 0
        finally:
            browser.close()

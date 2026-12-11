"""Every inspector control from one registry, in a real browser: a probe's fields use the field picker as
[[write_data]]'s do, a key naming a region is a dropdown of the case's regions (each with what it is, hovering one
shows it in the case view, "New region…" makes one), and a point probe lists only the keys a point probe reads.
Needs Google Chrome (Playwright's channel)."""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

import pytest

from .test_ui import open_app, pw  # noqa: F401  (fixtures)
from .test_ui_inspector import select, toml
from .ui.world import eventually, make_world, serve

pytestmark = pytest.mark.ui
sync_api = pytest.importorskip("playwright.sync_api")


@pytest.fixture(scope="module")
def page(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:  # noqa: F811
    with serve(*make_world(tmp_path_factory.mktemp("registry"))) as url:
        browser, pg = open_app(pw, "chromium", url)
        yield pg
        browser.close()


def labels(pg: Any) -> set[str]:
    return {t.replace("​", "") for t in pg.locator(".pgroup").first.locator(".plabel").all_inner_texts()}


def test_a_probes_fields_use_the_field_picker(page: Any) -> None:
    """They were once a free-text TOML box, while [[write_data]]'s had the picker."""
    pg = page
    select(pg, "wake_point")
    chips = pg.locator(".fchips[aria-label='Fields of probes[0].fields'] .fchip-name")
    eventually(chips.all_inner_texts, lambda names: names == ["U_Y", "P"])
    assert pg.locator("input[aria-label='probes[0].fields']").count() == 0


def test_a_region_key_lists_the_regions_previews_one_on_hover_and_makes_a_new_one(page: Any) -> None:
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    pg.locator(".case-tree .tree-row[data-key='el:write_data[0]']").click()
    dd = pg.locator(".dd[aria-label='write_data[0].region']")
    dd.click()
    items = pg.locator(".dd-pop .dd-item")
    names = [t.strip() for t in items.locator(".dd-label").all_inner_texts()]
    assert names[-1] == "New region…" and "cylinder" in names
    assert not [n for n in names if "[" in n]  # an inline region has no name to give
    items.filter(has_text="cylinder").first.hover()
    eventually(lambda: pg.evaluate("trame.state.get('case_highlight')"), lambda h: h == "cylinder")
    pg.keyboard.press("Escape")
    eventually(lambda: pg.evaluate("trame.state.get('case_highlight')"), lambda h: h == "")
    dd.click()
    items.filter(has_text="New region…").click()
    eventually(lambda: toml(pg), lambda t: 'rectangle = {type = "rectangle"' in t and 'region = "rectangle"' in t)
    dd.click()
    note = items.filter(has_text="rectangle").first.locator(".dd-note").inner_text()
    assert note.startswith("rectangle ") and "×" in note
    pg.keyboard.press("Escape")
    pg.get_by_role("button", name="Undo", exact=True).click()
    eventually(lambda: toml(pg), lambda t: 'rectangle = {type = "rectangle"' not in t)


def test_a_new_point_probe_lists_only_the_keys_a_point_probe_reads(page: Any) -> None:
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    row = pg.locator(".case-tree .tree-row[data-key='section:probes']")
    row.hover()
    row.locator("button.tadd").click()
    pg.locator(".add-menu .add-item", has_text="point").first.click()
    eventually(lambda: toml(pg), lambda t: 'type = "point"' in t)
    eventually(lambda: labels(pg), lambda shown: {"name", "type", "point", "fields", "interval"} <= shown)
    shown = labels(pg)
    unwanted = {"boundary", "boundary_type", "start", "end", "copies", "moment_center", "n_points", "pivot", "region"}
    unwanted |= {"angles", "center", "radius"}
    assert not unwanted & shown, unwanted & shown
    pg.get_by_role("button", name="Undo", exact=True).click()


def test_a_new_point_probe_keeps_its_general_options_under_more_options(page: Any) -> None:
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    row = pg.locator(".case-tree .tree-row[data-key='section:probes']")
    row.hover()
    row.locator("button.tadd").click()
    pg.locator(".add-menu .add-item", has_text="point").first.click()
    eventually(lambda: toml(pg), lambda t: 'type = "point"' in t)
    more = pg.locator(".pgroup").first.locator("button.more-options")
    eventually(more.inner_text, lambda t: t.startswith("More options ("))
    eventually(lambda: labels(pg), lambda shown: shown == {"name", "type", "point", "fields", "interval"})
    assert more.get_attribute("aria-expanded") == "false"
    more.click()
    eventually(lambda: labels(pg), lambda shown: {"reductions", "rotate", "sampling"} <= shown)
    assert more.inner_text() == "Fewer options" and more.get_attribute("aria-expanded") == "true"
    more.click()
    eventually(lambda: labels(pg), lambda shown: "reductions" not in shown)
    pg.get_by_role("button", name="Undo", exact=True).click()


def test_a_region_stays_outlined_while_its_row_has_the_focus(page: Any) -> None:
    """Hovering an option previewed it, but it went back to the page's own once the dropdown closed."""
    pg = page
    pg.click(".rail button[aria-label='Case setup']")
    pg.locator(".case-tree .tree-row[data-key='el:write_data[0]']").click()
    dd = pg.locator(".dd[aria-label='write_data[0].region']")
    dd.click()
    pg.locator(".dd-pop .dd-item").filter(has_text="cylinder").first.click()
    eventually(lambda: toml(pg), lambda t: 'region = "cylinder"' in t)
    eventually(lambda: pg.evaluate("trame.state.get('case_highlight')"), lambda h: h == "cylinder")
    pg.locator(".case-tree .tree-row[data-key='el:write_data[0]']").click()  # the row loses the focus
    eventually(lambda: pg.evaluate("trame.state.get('case_highlight')"), lambda h: h == "")
    dd.focus()
    eventually(lambda: pg.evaluate("trame.state.get('case_highlight')"), lambda h: h == "cylinder")
    pg.get_by_role("button", name="Undo", exact=True).click()

"""The expression builder in a real browser: it opens from a field's f(x) badge, its pickers insert the key's
variables and Mallard's functions, its preview follows the variables used (a number, a line, a color map, a color
map with sliders), over the mesh's box and [0, t_stop], keeps the last plot on an error, exports through the
shared image dialog and writes back to the field. Needs Google Chrome (Playwright's channel)."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from .test_ui import layout_problems, open_app, pw  # noqa: F401  (fixtures)
from .ui.world import eventually, make_world, serve

pytestmark = pytest.mark.ui
sync_api = pytest.importorskip("playwright.sync_api")
SHOTS = Path(os.environ["MALLARD_GUI_REVIEW_SHOTS"]) if os.environ.get("MALLARD_GUI_REVIEW_SHOTS") else None


@pytest.fixture(scope="module")
def page(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:  # noqa: F811
    with serve(*make_world(tmp_path_factory.mktemp("builder"), runs=False)) as url:
        browser, pg = open_app(pw, "chromium", url)
        yield pg
        browser.close()


def select(pg: Any, label: str) -> None:
    pg.click(".rail button[aria-label='Case setup']")
    pg.locator(".case-tree .tree-row", has=pg.locator(f".tlabel:text-is('{label}')")).first.click()
    pg.wait_for_selector(f".prop-title .name:text-is('{label}')")


def toml(pg: Any) -> str:
    return str(pg.evaluate("() => window.trame.state.get('toml_text')"))


def open_builder(pg: Any, node: str, path: str) -> Any:
    select(pg, node)
    pg.locator(f"button.fxb[aria-label='Build the expression of {path}']").click()
    dialog = pg.locator(".xb-modal")
    dialog.wait_for()
    return dialog


TEXTS = """svg => [...svg.querySelectorAll('text')].map(e => {
  const spans = [...e.querySelectorAll('tspan')];
  return (spans.length ? spans.map(s => s.textContent).join('') : e.textContent).replaceAll('\u00a0', ' ').trim();
})"""
AXIS_LABELS = """svg => Object.fromEntries(['x', 'y'].map(a => {
  const e = svg.querySelector(`[id="matplotlib.axis_${a === 'x' ? 1 : 2}"] > g:last-of-type text`);
  if (!e) return [a, ''];
  const spans = [...e.querySelectorAll('tspan')];
  const text = spans.length ? spans.map(s => s.textContent).join('') : e.textContent;
  return [a, text.replaceAll('\u00a0', ' ').trim()];
}))"""


def axis_labels(plot: Any) -> dict[str, str]:
    """The preview's axis labels as text: matplotlib draws the last text of each axis group as its label."""
    return dict(plot.evaluate(AXIS_LABELS))


def texts(plot: Any) -> str:
    """Every text of the preview, each as it reads (mathtext draws a label as one tspan per glyph)."""
    return "\n".join(plot.evaluate(TEXTS))


def typed(dialog: Any, text: str, kind: str) -> None:
    dialog.locator("textarea").fill(text)
    eventually(lambda: dialog.locator(".xb-kind").inner_text(), lambda k: k == kind)
    eventually(lambda: dialog.locator(".xb-busy").count(), lambda n: n == 0)


def shot(pg: Any, name: str) -> None:
    if SHOTS is not None:
        SHOTS.mkdir(parents=True, exist_ok=True)
        pg.screenshot(path=str(SHOTS / f"{name}.png"))


def test_the_preview_follows_the_variables_the_expression_uses(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "Initial state", "initialize.rho")
    assert dialog.locator(".xb-of").inner_text() == "of x, y, z"
    eventually(lambda: dialog.locator(".xb-value").inner_text(), lambda v: v == "1")  # the field's "1.0"
    assert dialog.locator(".xb-kind").inner_text() == "A constant"

    typed(dialog, "1 + 0.1 * x", "A line over its variable")
    plot = dialog.locator(".xb-plot svg")
    labels = axis_labels(plot)
    assert labels["x"] == "x (nd)" and labels["y"] == "rho (nd)"  # a nondimensional case: "nd" on every axis
    assert dialog.locator(".xb-slider").count() == 0
    x_range = [dialog.locator(f"input[aria-label='x {end}']").input_value() for end in ("from", "to")]
    lo, hi = (float(v) for v in x_range)
    assert lo < -20 and hi > 20  # the cylinder mesh's box, about ±25
    shot(pg, "1-line")

    typed(dialog, "1 + 0.1 * x * y", "A color map")
    assert dialog.locator(".xb-slider").count() == 0
    assert dialog.locator(".xb-chips .chip.used").all_inner_texts() == ["x", "y"]
    shot(pg, "2-map")

    typed(dialog, "1 + 0.1 * x * y * (1 + z)", "A color map")
    assert dialog.locator(".xb-slider").count() == 0  # z is 0 in 2D: no slider for it

    typed(dialog, "1 + x", "A line over its variable")  # a variable removed: back to a line
    assert dialog.locator(".xb-slider").count() == 0
    dialog.locator("button", has_text="Cancel").click()
    assert 'rho = "1.0"' in toml(pg)


def test_time_is_a_slider_over_zero_to_t_stop_and_axes_can_be_swapped(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "farfield", 'boundaries[name = "farfield"].T')
    typed(dialog, "0.7 + 0.01 * x * y * sin(t) * (1 + u)", "A color map")
    slider = dialog.locator(".xb-slider")
    assert slider.locator(".xb-label").all_inner_texts() == ["t", "u"]  # spatial axes, the rest on sliders
    assert dialog.locator(".xb-axes .dd").count() == 2
    assert [dialog.locator(f"input[aria-label='t {end}']").input_value() for end in ("from", "to")] == ["0", "160"]
    title = texts(dialog.locator(".xb-plot svg"))
    assert "at t = 0, u = 0.5" in title
    dialog.locator("input[aria-label='t slider']").fill("80")
    eventually(lambda: texts(dialog.locator(".xb-plot svg")), lambda t: "at t = 80, u = 0.5" in t)
    shot(pg, "3-map-slider")

    dialog.locator(".dd[aria-label='vertical axis']").click()
    pg.locator(".dd-pop .dd-item", has_text=re.compile(r"^t$")).click()
    eventually(lambda: slider.locator(".xb-label").all_inner_texts(), lambda v: v == ["y", "u"])
    eventually(lambda: axis_labels(dialog.locator(".xb-plot svg"))["y"], lambda t: t == "t (nd)")
    dialog.locator("button", has_text="Cancel").click()


def test_an_error_shows_inline_and_keeps_the_last_plot(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "Initial state", "initialize.rho")
    typed(dialog, "1 + 0.1 * x", "A line over its variable")
    before = dialog.locator(".xb-plot svg").inner_html()
    dialog.locator("textarea").fill("1 + 0.1 * q")
    error = dialog.locator(".xb-error")
    eventually(lambda: error.count() and error.inner_text(), lambda t: bool(t) and "unknown symbol 'q'" in t)
    assert dialog.locator(".xb-plot svg").inner_html() == before
    shot(pg, "4-error")
    dialog.locator("button", has_text="Cancel").click()


def test_pickers_insert_at_the_cursor_and_apply_writes_back(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "Initial state", "initialize.rho")
    text = dialog.locator("textarea")
    text.fill("1 + 0.1 * ")
    text.press("End")
    dialog.locator(".xb-q").fill("sine")
    items = dialog.locator(".xb-item")
    assert "sin(x)" in items.locator(".xb-name").all_inner_texts()
    items.filter(has_text=re.compile(r"^sin\(x\)")).first.click()
    dialog.locator(".xb-chips .chip", has_text="x").click()
    text.press("End")
    text.type(")")
    typed(dialog, text.input_value(), "A line over its variable")
    assert text.input_value() == "1 + 0.1 * sin(x)"
    for theme in ("dark", "light"):
        pg.evaluate(f"document.documentElement.dataset.theme = '{theme}'")
        problems = layout_problems(pg)
        assert not problems, problems
    dialog.locator("button", has_text="Apply").click()
    eventually(lambda: toml(pg), lambda t: 'rho = "1 + 0.1 * sin(x)"' in t)
    assert pg.locator(".xb-modal").count() == 0


def test_a_vector_is_built_one_component_at_a_time(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "Initial state", "initialize.u v")  # a component's own badge opens on it
    tabs = dialog.locator(".xb-comps .seg")
    assert tabs.all_inner_texts() == ["u", "v"]
    assert tabs.nth(1).get_attribute("aria-selected") == "true"
    eventually(lambda: dialog.locator("textarea").input_value(), lambda v: v.startswith("0.1 * exp("))
    tabs.nth(0).click()
    eventually(lambda: dialog.locator("textarea").input_value(), lambda v: v.startswith("0.2 * (1 - exp("))
    tabs.nth(1).click()
    eventually(lambda: dialog.locator("textarea").input_value(), lambda v: v.startswith("0.1 * exp("))
    typed(dialog, "0.05 * y", "A line over its variable")
    dialog.locator("button", has_text="Apply").click()
    eventually(lambda: toml(pg), lambda t: '"0.05 * y"]' in t)


def test_the_preview_exports_through_the_shared_image_dialog(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "Initial state", "initialize.rho")
    typed(dialog, "1 + 0.1 * x * y", "A color map")
    dialog.locator(".xb-phead button[aria-label='Export as an image']").click()
    export = pg.locator(".image-export .modal")
    export.wait_for()
    assert export.locator(".modal-head").inner_text() == "Export the expression's color map"
    assert export.locator("button.seg", has_text="SVG").is_enabled()
    shot(pg, "5-export")
    export.locator("button", has_text="Cancel").click()
    eventually(lambda: pg.locator(".image-export .modal").count(), lambda n: n == 0)
    dialog.locator("button", has_text="Cancel").click()


def test_functions_name_their_arguments_as_their_descriptions_do(page: Any) -> None:
    pg = page
    dialog = open_builder(pg, "Initial state", "initialize.rho")
    names = dialog.locator(".xb-item .xb-name").all_inner_texts()
    assert {"abs(x)", "atan2(y, x)", "pow(x, y)", "min(x, y, …)"} <= set(names)
    shot(pg, "6-functions")
    dialog.locator("button", has_text="Cancel").click()


LABEL_GLYPHS = """svg => [...svg.querySelectorAll('[id="matplotlib.axis_2"] > g:last-of-type tspan')].map(t => ({
  text: t.textContent.replaceAll('\u00a0', ' '), y: parseFloat(t.getAttribute('y')),
  size: parseFloat(t.style.fontSize), family: t.style.fontFamily}))"""


@pytest.fixture(scope="module")
def si_page(pw: Any, tmp_path_factory: pytest.TempPathFactory) -> Iterator[Any]:  # noqa: F811
    project, env = make_world(tmp_path_factory.mktemp("builder-si"), runs=False)
    path = project / "input.toml"
    path.write_text(path.read_text().replace('units = "nondimensional"\n', ""))
    with serve(project, env) as url:
        browser, pg = open_app(pw, "chromium", url)
        yield pg
        browser.close()


def test_a_dimensional_case_labels_the_key_in_its_unit_with_a_true_superscript(si_page: Any) -> None:
    pg = si_page
    dialog = open_builder(pg, "Initial state", "initialize.rho")
    typed(dialog, "1 + 0.1 * x", "A line over its variable")
    plot = dialog.locator(".xb-plot svg")
    assert axis_labels(plot)["x"] == "x"  # Mallard gives no unit for the variables (nor "nd": the case has units)
    glyphs = plot.evaluate(LABEL_GLYPHS)
    assert "".join(g["text"] for g in glyphs) == "rho (kg/m)3"
    base, sup = glyphs[0], glyphs[-1]
    assert sup["text"] == "3" and sup["size"] < base["size"] and sup["y"] < base["y"]  # raised and smaller
    literal = {g["family"] for g in glyphs[:3]}
    assert len(literal) == 1 and literal != {glyphs[4]["family"]}  # "rho" in the mono font, the unit not
    assert "Menlo" in next(iter(literal)) or "Mono" in next(iter(literal))
    for theme in ("light", "dark"):
        pg.evaluate(f"window.trame.state.set('theme', '{theme}')")
        dark = theme == "dark"
        eventually(plot.inner_html, lambda h: ("#ece4e7" in h) == dark)  # noqa: B023  (redrawn in the theme)
        shot(pg, f"7-dimensional-{theme}")
    dialog.locator("button", has_text="Cancel").click()

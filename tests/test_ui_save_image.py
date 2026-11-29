"""The image export of the case view, the results view (images and browser-drawn) and the plots: one dialog,
then the file at the path the save dialog gives. A view's PNG is of the pixels it is drawn with by default (2x at
pixel ratio 2), in the theme shown, with the picture the view shows; 1x and a width with the aspect ratio locked
give those sizes; a 3D view offers no SVG and says why; a plot's SVG is valid vector output. The button that
frames a zone has another icon."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from PIL import Image
from playwright import sync_api

from mallard_gui.ui.icons import ICONS
from mallard_gui.ui.image_export import NO_SVG
from mallard_gui.view.scene import THEMES

from .test_ui_view_camera import drag, open_run
from .test_ui_view_camera import pg as pg
from .test_ui_view_camera import world_url as world_url

pytestmark = pytest.mark.ui

# The desktop shell's save dialog, answering with the path the test set.
SHELL = "window.mallardShell = {choosePath: (req) => { window.__asked = req; return Promise.resolve(window.__path); }}"
VIEW_BUTTON = ".toolbar button[aria-label='Export as an image']:visible"
DIALOG = ".image-export .modal"
FILTERS = {
    "png": [{"name": "PNG image", "extensions": ["png"]}],
    "svg": [{"name": "SVG image", "extensions": ["svg"]}],
}


@pytest.fixture
def shell(pg: Any) -> Iterator[None]:
    pg.evaluate(SHELL)
    yield
    pg.evaluate("delete window.mallardShell")


def themed(pg: Any, theme: str) -> None:
    if pg.evaluate("trame.state.get('theme')") != theme:
        pg.locator("button[title='Light or dark theme']").click()
        pg.wait_for_function(f"trame.state.get('theme') === '{theme}'")
        pg.wait_for_timeout(600)


def choose(pg: Any, name: str) -> None:
    radio = pg.locator(DIALOG).get_by_role("radio", name=name, exact=True)
    radio.click()
    sync_api.expect(radio).to_have_attribute("aria-checked", "true")


def exported(pg: Any, button: Any, path: Path, fmt: str = "png", *, scale: str = "", width: int = 0) -> Path:
    """Click `button`, choose in the dialog and save: the file written at `path`."""
    path.unlink(missing_ok=True)
    pg.evaluate("p => { window.__path = p; window.__asked = null; }", str(path))
    sync_api.expect(button).to_have_count(1)
    button.click()
    sync_api.expect(pg.locator(DIALOG)).to_be_visible()
    choose(pg, fmt.upper())
    if scale:
        choose(pg, scale)
    if width:
        choose(pg, "Custom")
        field = pg.locator(DIALOG).get_by_label("width")
        field.fill(str(width))
        field.press("Tab")
        sync_api.expect(field).to_have_value(str(width))
    pg.locator(DIALOG).get_by_role("button", name="Save…").click()
    sync_api.expect(pg.locator(DIALOG)).to_have_count(0)
    pg.wait_for_function("window.__asked !== null")
    asked = pg.evaluate("window.__asked")
    assert asked["mode"] == "save" and asked["name"].endswith(f".{fmt}")
    assert asked["filters"] == FILTERS[fmt]
    for _ in range(100):
        if path.exists() and path.stat().st_size:
            break
        pg.wait_for_timeout(100)
    return path


def saved(pg: Any, path: Path, view: str) -> np.ndarray[Any, Any]:
    """The view's PNG at the dialog's default, as (H, W, 3): of the view's pixels, at ratio 2."""
    image = Image.open(exported(pg, pg.locator(VIEW_BUTTON), path, scale="2x"))
    assert image.format == "PNG"
    box = pg.locator(view).first.bounding_box()
    assert image.size == (round(2 * box["width"]), round(2 * box["height"]))
    return np.asarray(image.convert("RGB")).astype(float)


def background(theme: str) -> np.ndarray[Any, Any]:
    return 255 * np.array(THEMES[theme]["background"])


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("mode", ["images", "geometry"])
def test_the_camera_button_saves_the_results_view(pg: Any, shell: None, tmp_path: Path, mode: str, theme: str) -> None:
    open_run(pg, "box-1", mode)
    themed(pg, theme)
    drag(pg, 90, 50)  # an orbit: the file is of the view as it is, not as it opened
    pg.wait_for_timeout(700)
    shown = pg.locator(".results-view").first.bounding_box()
    page_shot = pg.screenshot(clip=shown)
    image = saved(pg, tmp_path / "view.png", ".results-view")
    assert np.abs(image[3, 3] - background(theme)).sum() < 12  # the theme's background at its corner
    drawn = np.abs(image - background(theme)).sum(axis=2) > 40
    page_pixels = np.asarray(Image.open(io.BytesIO(page_shot)).convert("RGB")).astype(float)
    on_page = np.abs(page_pixels - page_pixels[3, 3]).sum(axis=2) > 40
    h, w = drawn.shape
    # The same picture as the page's: the box drawn over the same middle of the view (the page lays its
    # legend, colorbar and readout over the corners, the file its time and colorbar).
    mid = (slice(h // 4, 3 * h // 4), slice(w // 4, 3 * w // 4))
    assert (drawn[mid] == on_page[mid]).mean() > 0.97
    assert 0.1 < drawn[mid].mean() < 1.0
    themed(pg, "light")


@pytest.mark.parametrize("theme", ["light", "dark"])
def test_the_camera_button_saves_the_case_view(pg: Any, shell: None, tmp_path: Path, theme: str) -> None:
    pg.click(".rail button[aria-label='Case setup']")
    pg.wait_for_selector(".viewport:not(.results-view) canvas", state="visible", timeout=30_000)
    pg.wait_for_function("!!window.mallardZoom.camera('caseview')", timeout=30_000)
    themed(pg, theme)
    pg.mouse.move(700, 500)
    pg.mouse.wheel(0, -300)  # zoomed: the file is of the view as it is
    pg.wait_for_timeout(500)
    image = saved(pg, tmp_path / "case.png", ".viewport:not(.results-view)")
    assert np.abs(image[3, 3] - background(theme)).sum() < 12
    drawn = np.abs(image - background(theme)).sum(axis=2) > 40
    assert 0.02 < drawn.mean() < 0.9  # the mesh and the zones, drawn
    pg.keyboard.press("f")
    themed(pg, "light")


def test_framing_a_zone_is_not_the_camera_button(pg: Any) -> None:
    """The camera icon framed the selection and saved nothing."""
    pg.click(".rail button[aria-label='Case setup']")
    frame = pg.locator(".toolbar button[aria-label='Frame the selected zone']:visible")
    camera = pg.locator(VIEW_BUTTON)
    sync_api.expect(frame).to_have_count(1)
    sync_api.expect(camera).to_have_count(1)
    assert ICONS["frame"] != ICONS["camera"]
    assert pg.evaluate("e => e.querySelector('path').getAttribute('d')", frame.element_handle()) != pg.evaluate(
        "e => e.querySelector('path').getAttribute('d')", camera.element_handle()
    )


def test_a_3d_view_exports_a_png_at_the_resolution_chosen_and_no_svg(pg: Any, shell: None, tmp_path: Path) -> None:
    open_run(pg, "box-1", "images")
    box = pg.locator(".results-view").first.bounding_box()
    with Image.open(exported(pg, pg.locator(VIEW_BUTTON), tmp_path / "one.png", scale="1x")) as im:
        assert im.size == (round(box["width"]), round(box["height"]))
    with Image.open(exported(pg, pg.locator(VIEW_BUTTON), tmp_path / "wide.png", width=1000)) as im:
        assert im.size == (1000, round(1000 * box["height"] / box["width"]))  # the aspect ratio locked
    pg.locator(VIEW_BUTTON).click()
    dialog = pg.locator(DIALOG)
    svg = dialog.get_by_role("radio", name="SVG", exact=True)
    sync_api.expect(svg).to_be_disabled()
    sync_api.expect(dialog.locator(f"span[title='{NO_SVG}']")).to_have_count(1)
    sync_api.expect(dialog.get_by_role("radio", name="Custom")).to_have_attribute("aria-checked", "true")
    sync_api.expect(dialog.get_by_label("width")).to_have_value("1000")  # the last choice for this kind of view
    dialog.get_by_role("button", name="Cancel").click()
    sync_api.expect(dialog).to_have_count(0)


def test_a_plot_exports_valid_svg_and_a_png_at_4x(pg: Any, shell: None, tmp_path: Path) -> None:
    pg.click(".rail button[aria-label='Runs']")
    pg.locator(".panel:has(> .panel-head > span:text-is('Runs')) .run-row", has_text="input-1").click()
    drawn = "[0, 1, 2, 3].findIndex(i => (trame.state.get('m_chart_' + i) || {}).series?.length > 0)"
    pg.wait_for_function(f"{drawn} >= 0", timeout=30_000)
    i = pg.evaluate(drawn)
    plot = pg.locator(".runs-plots .plot").nth(i)
    button = plot.get_by_role("button", name="Image")
    root = ET.parse(exported(pg, button, tmp_path / "plot.svg", "svg")).getroot()
    assert root.tag == "{http://www.w3.org/2000/svg}svg"
    assert (
        root.find(".//{http://www.w3.org/2000/svg}image") is None
        and root.find(".//{http://www.w3.org/2000/svg}path") is not None
    )
    box = pg.locator(f"#m_chart_{i}").bounding_box()
    with Image.open(exported(pg, button, tmp_path / "plot.png", scale="4x")) as im:
        assert im.format == "PNG" and im.size == (round(4 * box["width"]), round(4 * box["height"]))

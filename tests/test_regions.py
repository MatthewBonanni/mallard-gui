from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from mallard_gui.input_doc import InputDocument
from mallard_gui.mallard import KeyInfo, parse_catalog
from mallard_gui.setup import regions as rg
from mallard_gui.setup.geometry import preview

from .conftest import FIXTURES, fixture_json

BOUNDS = (-25.0, 25.0, -25.0, 25.0, 0.0, 0.0)


@pytest.fixture
def doc(tmp_path: Path) -> InputDocument:
    path = tmp_path / "input.toml"
    path.write_text((FIXTURES / "cylinder_input.toml").read_text(encoding="utf-8"), encoding="utf-8")
    return InputDocument(path)


def test_inline_regions_are_found_wherever_a_region_is_used(doc: InputDocument) -> None:
    found = {e.path: e.label for e in rg.regions(doc)}
    assert found["write_data[2].region"] == "near_wake"
    assert found["write_data[3].regions[0]"] == "wake 1"
    assert len([p for p in found if p.startswith("write_data[3].regions")]) == 3
    assert all(not p.startswith("probes") for p in found)  # a probe's geometry is not a region


def test_selector_paths_are_the_case_view_block_names(doc: InputDocument) -> None:
    assert rg.selector_path(doc.data, ["write_data", 2, "region"]) == 'write_data[prefix = "./solut/near_wake"].region'


def test_probes_with_a_geometry_are_listed_and_boundary_probes_are_not(doc: InputDocument) -> None:
    assert [e.label for e in rg.probes(doc)] == ["wake_point", "wake_arc"]


def test_promote_moves_the_table_to_regions_and_references_it(doc: InputDocument) -> None:
    path = rg.promote(doc, "write_data[2].region")
    assert path == "regions.near_wake"
    data = tomllib.loads(doc.text)
    assert data["write_data"][2]["region"] == "near_wake"
    assert data["regions"]["near_wake"] == {"type": "rectangle", "center": [3.0, 0.0], "size": [6.0, 3.0]}
    assert "# Often, and small" in doc.text  # the rest of the file is kept
    assert rg.uses(doc)["near_wake"] == ["write_data[2].region"]
    assert rg.regions(doc)[0].named


def test_add_region_names_it_freely_and_sizes_it_to_the_domain(doc: InputDocument) -> None:
    assert rg.add_region(doc, "rectangle", 2, BOUNDS) == "regions.rectangle"
    assert rg.add_region(doc, "rectangle", 2, BOUNDS) == "regions.rectangle_2"
    table = tomllib.loads(doc.text)["regions"]["rectangle"]
    assert table == {"type": "rectangle", "center": [0.0, 0.0], "size": [20.0, 10.0]}


def test_use_in_gives_a_feature_the_region(doc: InputDocument) -> None:
    rg.add_region(doc, "disk", 2, BOUNDS, name="heater")
    rg.use_in(doc, "heater", "write_data[0]")
    assert tomllib.loads(doc.text)["write_data"][0]["region"] == "heater"


def test_add_probe_appends_an_element_with_a_geometry(doc: InputDocument) -> None:
    index = rg.add_probe(doc, "line", 2, BOUNDS)
    el = tomllib.loads(doc.text)["probes"][index]
    assert el["type"] == "line" and el["name"] == "line" and el["n_points"] == 51
    assert len(rg.probes(doc)) == 3


def test_templates_exist_for_every_offered_type() -> None:
    for kind in {*rg.REGION_TYPES_2D, *rg.PROBE_TYPES_2D}:
        assert rg.template(kind, 2, BOUNDS)["type"] == kind
    for kind in {*rg.REGION_TYPES_3D, *rg.PROBE_TYPES_3D}:
        assert rg.template(kind, 3, (0, 1, 0, 1, 0, 1))["type"] == kind


def test_use_in_offers_the_elements_of_arrays_whose_region_key_the_catalog_has(doc: InputDocument) -> None:
    assert rg.features(doc, ["write_data.region", "probes.region", "probes.fields", "regions"]) == [
        *(f"write_data[{i}]" for i in range(5)),
        *(f"probes[{i}]" for i in range(3)),
    ]


def stated_catalog(stated: bool = True) -> dict[str, KeyInfo]:
    """The captured general catalog; `stated`, with Mallard #1883's region and probe keys
    (fixtures/general_keys_1883.json): the keys each type requires and what they hold."""
    data = fixture_json("general_keys.json")
    if stated:
        data["keys"].update(fixture_json("general_keys_1883.json"))
    return parse_catalog(data)


CUBE = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0)


def test_add_offers_the_types_the_case_build_accepts() -> None:
    catalog = stated_catalog()
    regions2, regions3 = (rg.offered_types(catalog, rg.REGIONS, d) for d in (2, 3))
    probes2, probes3 = (rg.offered_types(catalog, rg.PROBES, d) for d in (2, 3))
    assert "box" in regions3 and "box" not in regions2
    assert "surface" in probes3 and "surface" not in probes2
    assert {"circle", "frustum", "stl", "where"} <= set(regions2)
    assert {"plane", "curve", "cut_plane"} <= set(probes2)


def test_add_starts_each_type_from_the_keys_the_catalog_says_it_requires() -> None:
    catalog = stated_catalog()
    assert rg.starting_table("frustum", 3, CUBE, catalog, rg.REGIONS) == {
        "type": "frustum",
        "axis": [0.0, 0.0, 1.0],
        "base": [0.5, 0.5, 0.5],
        "base_radius": 0.1,
        "length": 0.2,
    }
    # A 3D circle lies in a plane, a 2D one does not
    assert rg.starting_table("circle", 3, CUBE, catalog, rg.REGIONS)["normal"] == [0.0, 0.0, 1.0]
    assert "normal" not in rg.starting_table("circle", 2, BOUNDS, catalog, rg.REGIONS)
    # Radii nested in one another start apart
    annulus = rg.starting_table("annulus", 2, BOUNDS, catalog, rg.REGIONS)
    assert annulus["inner_radius"] < annulus["radius"]
    # A half-space's own point puts it through the middle of the domain, not the origin
    assert rg.starting_table("half_space", 3, CUBE, catalog, rg.REGIONS)["point"] == [0.5, 0.5, 0.5]
    # A plane probe's corners differ, and its counts are a pair in 3D and a count in 2D
    plane = rg.starting_table("plane", 3, CUBE, catalog, rg.PROBES)
    assert plane["start"] != plane["end"] and plane["start"][2] == plane["end"][2] and plane["n_points"] == [16, 16]
    assert rg.starting_table("plane", 2, BOUNDS, catalog, rg.PROBES)["n_points"] == 16
    assert rg.starting_table("arc", 2, BOUNDS, catalog, rg.PROBES)["angles"] == [-45.0, 45.0]
    assert len(rg.starting_table("polyline", 2, BOUNDS, catalog, rg.PROBES)["vertices"]) == 3
    # What no shape tells (an expression, a file) is left for the user
    assert rg.starting_table("surface", 3, CUBE, catalog, rg.PROBES) == {"type": "surface", "n_points": [16, 16]}
    assert rg.starting_table("stl", 3, CUBE, catalog, rg.REGIONS) == {"type": "stl"}


def test_add_region_takes_its_table_from_the_catalog(doc: InputDocument) -> None:
    rg.add_region(doc, "ellipse", 2, BOUNDS, catalog=stated_catalog())
    table = tomllib.loads(doc.text)["regions"]["ellipse"]
    assert table == {"type": "ellipse", "center": [0.0, 0.0], "semi_axes": [20.0, 10.0]}


def test_a_catalog_that_does_not_say_what_keys_hold_keeps_the_templates() -> None:
    catalog = stated_catalog(stated=False)
    assert rg.offered_types(catalog, rg.REGIONS, 3) == list(rg.REGION_TYPES_3D)
    assert rg.offered_types(catalog, rg.PROBES, 2) == list(rg.PROBE_TYPES_2D)
    for kind in ("rectangle", "disk", "line"):
        table = rg.REGIONS if kind != "line" else rg.PROBES
        assert rg.starting_table(kind, 2, BOUNDS, catalog, table) == rg.template(kind, 2, BOUNDS)


def test_every_type_add_offers_is_drawn_from_its_starting_table() -> None:
    """What Add starts is drawn at once, but for the types whose start leaves a key to the user (a file, an
    expression, the regions of a boolean) and those the solution defines (where, isosurface), which the check's
    view draws."""
    catalog = stated_catalog()
    for dim, bounds in ((2, BOUNDS), (3, CUBE)):
        for table, kinds in ((rg.REGIONS, rg.offered_types(catalog, rg.REGIONS, dim)), (rg.PROBES, None)):
            for kind in kinds or rg.offered_types(catalog, rg.PROBES, dim):
                start = rg.starting_table(kind, dim, bounds, catalog, table)
                p = preview(start, dim, {}, bounds, None, lambda text, variables, grid: None)
                waiting = {"stl", "obj", "implicit", "where", "isosurface", "curve", "surface"}
                waiting |= {"union", "intersection", "difference", "boundary", "interior"}
                assert bool(p.poly.GetNumberOfPoints()) == (kind not in waiting), (dim, kind, p.note)

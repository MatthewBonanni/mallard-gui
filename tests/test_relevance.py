"""Only the keys that apply: one test (`Session.irrelevant`) every page's keys pass, from Mallard's catalog (the types
that read a key, the key it is an alternative to) and a marked fallback where the catalog says nothing yet. A key
that does not apply is left out unless the input sets it, then shown with why."""

from __future__ import annotations

from pathlib import Path

from .conftest import fixture_json
from .test_inspector import ExtraCatalog, rows, session


def probe(project: Path, entry: dict[str, object]) -> dict[str, dict[str, object]]:
    s = session(project)  # the captured general catalog describes the probe keys
    new = s.add_entry("probes", values=entry)
    s.case_catalog = None  # the case's own catalog lists every key a probe could read
    return rows(s, f"el:{new}", new)


def test_a_point_probe_shows_its_keys_and_not_those_of_other_geometries(cylinder_project: Path) -> None:
    """It once listed boundary, boundary_type, end, start, copies, moment_center, n_points and pivot too."""
    shown = probe(cylinder_project, {"name": "p", "type": "point", "point": [2.0, 0.0], "fields": ["P"]})
    assert {"name", "type", "point", "fields", "interval"} <= set(shown)
    hidden = {"boundary", "boundary_type", "region", "start", "end", "copies", "moment_center", "n_points", "pivot"}
    hidden |= {"angles", "center", "radius"}
    assert not hidden & set(shown), hidden & set(shown)


def test_a_line_probe_shows_its_ends_and_samples(cylinder_project: Path) -> None:
    shown = probe(cylinder_project, {"name": "l", "type": "line", "start": [1.0, 0.0], "end": [2.0, 0.0]})
    assert {"start", "end", "n_points"} <= set(shown)
    assert not {"point", "boundary", "region"} & set(shown)


def test_a_key_that_does_not_apply_but_is_set_still_shows_with_why(cylinder_project: Path) -> None:
    shown = probe(cylinder_project, {"name": "p", "type": "point", "point": [2.0, 0.0], "start": [1.0, 0.0]})
    assert shown["start"]["unread"] == "not read by a point entry"
    assert "does not apply" in str(shown["start"]["error"])


def test_a_point_probe_puts_its_general_options_under_more_options(cylinder_project: Path) -> None:
    """Every probe option the catalog has once showed as a row: reductions' seven boxes, the transforms, spectra."""
    s = session(cylinder_project)
    new = s.add_entry("probes", values={"name": "p", "type": "point", "point": [2.0, 0.0], "fields": ["P"]})
    s.case_catalog = None
    group = next(g for g in s.properties(f"el:{new}")["groups"] if g["id"] == new)
    first = [r["label"] for r in group["rows"] if not r["more"] and r["label"]]
    assert set(first) == {"name", "type", "point", "fields", "interval"}, first
    more = {r["label"] for r in group["rows"] if r["more"]}
    assert {"reductions", "rotate", "spectra", "sampling", "file"} <= more
    assert group["more"] == len([r for r in group["rows"] if r["more"]])
    assert [r["more"] for r in group["rows"]] == sorted(r["more"] for r in group["rows"])  # essential ones first


def test_a_set_option_stays_out_of_more_options(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    new = s.add_entry("probes", values={"name": "p", "type": "point", "point": [2.0, 0.0], "reductions": ["mean"]})
    s.case_catalog = None
    group = next(g for g in s.properties(f"el:{new}")["groups"] if g["id"] == new)
    assert not next(r for r in group["rows"] if r["label"] == "reductions")["more"]


def test_a_boundarys_local_coordinates_show_once_an_expression_reads_them(cylinder_project: Path) -> None:
    """The catalog's `when` ("an expression of the entry reads u or v") on the zone page's own rows."""
    general = fixture_json("general_keys.json")["keys"]
    when = {"origin": "u or v", "toward": "u or v", "corners": "u or v", "walls": "n or n_m"}
    extra = {
        f"boundaries.{k}": {**general[f"boundaries.{k}"], "when": f"an expression of the entry reads {w}"}
        for k, w in when.items()
    }
    s = session(cylinder_project, ExtraCatalog(extra))

    def coords() -> list[str]:
        page = s.properties("zone:farfield")["groups"]
        return [r["label"] for g in page if g["title"] == "Local coordinates" for r in g["rows"]]

    assert coords() == []
    s.set_value('boundaries[name = "farfield"].u', '"10 * (1 - n)"')
    assert coords() == ["walls"]
    s.set_value('boundaries[name = "farfield"].u', '"10 * u"')
    assert coords() == ["origin", "toward", "corners"]


def test_a_list_of_regions_is_a_box_per_region_and_new_region_adds_one(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    s.case_catalog = None
    s.doc.set("write_data[0].format", "vtkhdf")
    s.doc.set("write_data[0].regions", ["cylinder"])
    s.doc.commit()
    row = rows(s, "el:write_data[0]", "write_data[0]")["regions"]
    assert row["widget"] == "checks" and row["new"] == "regions" and row["reference"] == "regions"
    assert {"value": "cylinder", "on": True, "unknown": False} in row["checks"]
    name = s.new_region_for("write_data[0].regions", [0.0, 1.0, 0.0, 1.0, 0.0, 0.0])
    assert s.doc.get("write_data[0].regions") == ["cylinder", name]
    assert rows(s, "el:write_data[0]", "write_data[0]")["regions"]["option_notes"][name].startswith("rectangle ")


def test_an_array_of_tables_named_like_a_list_of_names_stays_one(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    assert not s.lists_names("initialize.regions") and not s.lists_names("regions")
    assert s.lists_names("periodic.zones") and s.lists_names('boundaries[name = "farfield"].walls')


class StatedCatalog(ExtraCatalog):
    """A build whose general catalog says what keys name and when they are read (Mallard #1843): the captured
    catalog with the `references`, `for_types` and `with` of Mallard's (fixtures/general_keys_1843.json)."""

    def __init__(self, changes: dict[str, dict[str, object]] | None = None) -> None:
        general = fixture_json("general_keys.json")["keys"]
        stated = fixture_json("general_keys_1843.json")
        extra = {k: {**general[k], **fields, **(changes or {}).get(k, {})} for k, fields in stated.items()}
        super().__init__(extra)


def stated_probe(project: Path, entry: dict[str, object]) -> dict[str, dict[str, object]]:
    s = session(project, StatedCatalog())
    assert s.states_applicability()
    new = s.add_entry("probes", values=entry)
    s.case_catalog = None
    return rows(s, f"el:{new}", new)


def test_a_point_probe_shows_the_keys_mallard_says_it_reads(cylinder_project: Path) -> None:
    shown = stated_probe(cylinder_project, {"name": "p", "type": "point", "point": [2.0, 0.0], "fields": ["P"]})
    assert {"name", "type", "point", "fields", "interval"} <= set(shown)
    hidden = {"boundary", "boundary_type", "region", "start", "end", "copies", "moment_center", "n_points", "pivot"}
    assert not hidden & set(shown), hidden & set(shown)


def test_keys_read_with_another_key_show_once_it_is_set(cylinder_project: Path) -> None:
    line = {"name": "l", "type": "line", "start": [2.0, 0.0], "end": [3.0, 0.0], "n_points": 4}
    assert "pivot" not in stated_probe(cylinder_project, line)
    assert "pivot" in stated_probe(cylinder_project, {**line, "rotate": 30.0})
    region = stated_probe(cylinder_project, {"name": "r", "region": "cylinder", "fields": ["P"]})
    assert {"copies", "region"} <= set(region)
    assert "moment_center" not in region


def test_for_types_shows_a_key_where_mallard_read_it_and_never_hides_one(cylinder_project: Path) -> None:
    """`for_types` lists the types Mallard's inputs had a key read under: known to apply, not complete. A type
    it lists overrides the GUI's guesses; a type it leaves out hides nothing on that alone."""
    point = {"name": "p", "type": "point", "point": [2.0, 0.0], "fields": ["P"]}
    assert "n_points" not in stated_probe(cylinder_project, point)  # APPLIES_FALLBACK: a point has one sample
    s = session(cylinder_project, StatedCatalog({"probes.n_points": {"for_types": ["point"]}}))
    new = s.add_entry("probes", values=point)
    s.case_catalog = None
    assert "n_points" in rows(s, f"el:{new}", new)
    circle = {"name": "c", "type": "circle", "center": [2.0, 0.0], "radius": 0.5, "n_points": 8, "rotate": 30.0}
    assert "pivot" in stated_probe(cylinder_project, circle)  # for_types lists only line


def test_a_stated_catalog_replaces_the_name_fallbacks(cylinder_project: Path) -> None:
    """The name `fields` made any such key a field list; Mallard's `references` says which are."""
    s = session(cylinder_project, StatedCatalog({"probes.fields": {"references": ""}}))
    new = s.add_entry("probes", values={"name": "p", "type": "point", "point": [2.0, 0.0]})
    assert s.field_catalog(f"{new}.fields") is None
    stated = StatedCatalog().list_keys()[0]
    assert stated is not None and stated["probes.fields"].references == "fields"
    assert session(cylinder_project, StatedCatalog()).field_catalog(f"{new}.fields") is not None

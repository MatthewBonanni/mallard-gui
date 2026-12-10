"""The inspector's catalog side without the UI: every key a table takes, set or not; writing an unset key into its
table and resetting it; entries added, duplicated and deleted (with undo); and presets as Mallard resolves them."""

from __future__ import annotations

import tomllib
from pathlib import Path
from typing import Any

import pytest

from mallard_gui.mallard import KeyInfo, Mallard, parse_catalog, site_url
from mallard_gui.presets import SetupError, compute, parse_preset_line
from mallard_gui.session import Session, catalog_path

from .conftest import FakeMallard, fixture_json


def session(project: Path, mallard: FakeMallard | None = None) -> Session:
    s = Session(project, mallard or FakeMallard())  # type: ignore[arg-type]
    s.refresh_catalog()
    s.check()
    return s


def groups(s: Session, node: str) -> dict[str, dict[str, Any]]:
    return {g["id"]: g for g in s.properties(node)["groups"]}


def rows(s: Session, node: str, group: str) -> dict[str, dict[str, Any]]:
    return {r["label"]: r for r in groups(s, node)[group]["rows"]}


def every_row(s: Session, node: str) -> dict[str, dict[str, Any]]:
    """The labeled rows of a page, in its alternatives' groups too."""
    return {r["label"]: r for g in groups(s, node).values() for r in g["rows"] if r["label"]}


class ExtraCatalog(FakeMallard):
    """A build whose general catalog has keys the captured one does not."""

    def __init__(self, extra: dict[str, dict[str, Any]]) -> None:
        super().__init__()
        self.extra_keys = extra

    def list_keys(self, input_file: Path | None = None) -> tuple[dict[str, KeyInfo] | None, list[Any]]:
        if input_file is not None:
            return super().list_keys(input_file)
        data = fixture_json("general_keys.json")
        data["keys"].update(self.extra_keys)
        return parse_catalog(data), []


def test_a_section_the_input_leaves_out_lists_every_key_with_its_default(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    assert "les" not in s.doc.data
    les = rows(s, "section:les", "les")
    assert set(les) == {"C", "Pr_t", "Sc_t", "dynamic", "filter_width", "gradients", "model"}
    assert not any(r["set"] for r in les.values())
    # The case is 2D: the catalog's per-dimension default, as a placeholder
    assert (les["model"]["placeholder"], les["model"]["widget"]) == ("wale", "select")
    assert les["C"]["placeholder"] == "0.07"
    assert les["model"]["help"]["values"] == "sigma, smagorinsky, vreman, wale"
    # Its tables too, collapsed while they set nothing, with their own keys
    nested = groups(s, "section:les")["les.combustion"]
    assert nested["collapsed"] and nested["depth"] == 1
    assert "T_burnt" in {r["label"] for r in nested["rows"]}
    assert "les" not in s.doc.data  # showing them writes nothing


def test_setting_an_unset_key_writes_it_into_its_table(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    s.set_value("les.model", "smagorinsky")
    s.set_value("les.combustion.n_res", "3")
    s.set_value("numerics.face_reconstruction.bound_preserving", "true")
    text = s.doc.text
    assert '[les]\nmodel = "smagorinsky"\ncombustion.n_res = 3' in text
    assert "order = 3\nbound_preserving = true" in text
    assert text.startswith("# Flow past a circular cylinder")  # comments kept
    data = tomllib.loads(text)
    assert data["les"] == {"model": "smagorinsky", "combustion": {"n_res": 3}}
    assert rows(s, "section:les", "les")["model"]["set"]


def test_reset_removes_a_key_so_its_default_applies(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    s.set_value("les.model", "vreman")
    s.reset_key("les.model")
    assert "model" not in s.doc.data["les"]
    row = rows(s, "section:les", "les")["model"]
    assert not row["set"] and row["placeholder"] == "wale"


def test_entries_of_arrays_of_tables_are_added_duplicated_and_deleted(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    for array in ("sponges", "sources"):
        before = s.doc.text
        new = s.add_entry(array)
        assert new == f"{array}[0]" and f"[[{array}]]" in s.doc.text
        assert s.node_of_key(new) == f"el:{new}"
        assert "strength" in rows(s, f"el:{new}", new) or "rho" in rows(s, f"el:{new}", new)
        copy = s.duplicate_entry(new)
        assert copy == f"{array}[1]" and len(s.doc.data[array]) == 2
        s.delete_entry(new)
        assert len(s.doc.data[array]) == 1
        assert s.doc.undo() and len(s.doc.data[array]) == 2
        s.delete_entry(f"{array}[1]")
        s.delete_entry(f"{array}[0]")
        assert array not in s.doc.data
        assert tomllib.loads(s.doc.text) == tomllib.loads(before)


def test_a_duplicate_gets_its_own_name(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    new = s.duplicate_entry("probes[0]")
    assert s.doc.get(f"{new}.name") == s.doc.get("probes[0].name") + "_copy"
    assert s.doc.data["probes"][1]["name"] == "wake_point_copy"


def test_a_section_shows_its_arrays_with_add_and_each_entry_with_duplicate_and_delete(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    write_data = groups(s, "section:output")["write_data"]
    assert write_data["add"]["path"] == "write_data"
    assert [r["entry"] for r in write_data["rows"]] == [f"write_data[{i}]" for i in range(5)]
    assert groups(s, "section:sponges")["sponges"]["note"] == "none yet"


def test_arrays_inside_a_table_add_entries_in_place(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    head = groups(s, "section:initialize")["initialize.regions"]
    assert head["add"]["path"] == "initialize.regions"
    new = s.add_entry("initialize.regions")
    assert new == "initialize.regions[0]"
    assert tomllib.loads(s.doc.text)["initialize"]["regions"] == [{}]
    assert s.doc.text.index("[[initialize.regions]]") < s.doc.text.index("[[boundaries]]")
    entry = groups(s, "section:initialize")["initialize.regions[0]"]
    assert entry["entry"] == new
    assert rows(s, "section:initialize", new)["region"]["widget"] == "select"  # the case's regions


def test_the_catalog_alone_decides_keys_and_entry_types(cylinder_project: Path) -> None:
    """A key and a repeatable entry the GUI has never heard of appear, with Add offering the entry's types."""
    extra = {
        "les.backscatter": {"type": "bool", "default": "false", "dims": [2, 3]},
        "injectors": {"type": "array", "dims": [2, 3]},
        "injectors.name": {"type": "string", "required": True, "dims": [2, 3]},
        "injectors.type": {"type": "string", "values": ["cone", "point"], "dims": [2, 3]},
        "injectors.rate": {"type": "number", "required": True, "dims": [2, 3]},
    }
    s = session(cylinder_project, ExtraCatalog(extra))
    assert rows(s, "section:les", "les")["backscatter"]["placeholder"] == "false"
    assert "section:injectors" in {n["id"] for n in s.tree()}
    add = groups(s, "section:injectors")["injectors"]["add"]
    assert add == {"path": "injectors", "types": ["cone", "point"]}
    new = s.add_entry("injectors", "cone")
    # The type chosen and a unique name; the required rate is left for the user, flagged until set
    assert s.doc.data["injectors"] == [{"type": "cone", "name": "injectors_1"}]
    rate = rows(s, f"el:{new}", new)["rate"]
    assert rate["required"] and not rate["set"]


def test_without_mallards_catalog_the_panel_says_why(cylinder_project: Path) -> None:
    class NoCatalog(FakeMallard):
        def list_keys(self, input_file: Path | None = None) -> tuple[dict[str, KeyInfo] | None, list[Any]]:
            if input_file is None:
                from mallard_gui.mallard import Diagnostic

                return None, [Diagnostic("error", "E-LIST", "the key catalog docs/input-keys is in none of ...")]
            return super().list_keys(input_file)

    s = session(cylinder_project, NoCatalog())
    assert "docs/input-keys" in s.general_error


# Presets


def test_the_preset_line_names_the_preset_and_the_keys_set_over_it() -> None:
    line = parse_preset_line('les (the input sets numerics.riemann_solver = "RHLL", run.cfl = 1)')
    assert line is not None and (line.name, line.default) == ("les", False)
    assert line.overrides == {"numerics.riemann_solver": '"RHLL"', "run.cfl": "1"}
    default = parse_preset_line("high_order (the default since 0.10.0, first order before: ...)")
    assert default is not None and default.default and default.overrides == {}
    assert parse_preset_line(None) is None


def preset_input(project: Path, numerics: str, cfl: bool = False) -> None:
    path = project / "input.toml"
    text = path.read_text()
    start, end = text.index("[numerics]"), text.index("[physics]")
    text = text[:start] + numerics + "\n" + text[end:]
    if not cfl:
        text = text.replace("cfl = 1.0\n", "")
    path.write_text(text)


def test_presets_come_from_mallards_resolution(cylinder_project: Path) -> None:
    preset_input(cylinder_project, '[numerics]\npreset = "les"\nriemann_solver = "RHLL"\n')
    s = session(cylinder_project)
    view = s.refresh_presets()["numerics.preset"]
    assert (view.active, view.explicit) == ("les", True)
    assert view.overrides == {"numerics.riemann_solver": "RHLL"}
    # What each preset fills is what the resolutions differ in
    assert view.fills["les"]["numerics.time_integrator"] == "SSPRK54"
    assert view.fills["les"]["run.cfl"] == 2.0
    assert view.fills["second_order"]["numerics.riemann_solver"] == "RHLL"
    assert view.effective["numerics.convective_flux"] == "hybrid"
    assert view.to_dict()["status"] == "preset les, 1 override"
    rows_ = rows(s, "section:numerics", "numerics")
    assert rows_["riemann_solver"]["origin"] == "override"
    assert (rows_["convective_flux"]["origin"], rows_["convective_flux"]["placeholder"]) == ("preset", "hybrid")
    assert every_row(s, "section:run")["cfl"]["origin"] == "preset"


def test_a_preset_value_mallard_changes_shows_without_a_gui_change(cylinder_project: Path) -> None:
    class NewerPresets(FakeMallard):
        def resolve(self, input_file: Path) -> dict[str, Any] | None:
            out = super().resolve(input_file)
            if out is not None and out["numerics"].get("preset") == "les":
                out["numerics"]["time_integrator"] = "RK4"
            return out

    preset_input(cylinder_project, '[numerics]\npreset = "les"\n')
    s = session(cylinder_project, NewerPresets())
    view = s.refresh_presets()["numerics.preset"]
    assert view.fills["les"]["numerics.time_integrator"] == "RK4"
    assert "RK4" in view.summary("les")


def test_switching_presets_says_what_changes_and_keeps_or_drops_overrides(cylinder_project: Path) -> None:
    preset_input(cylinder_project, '[numerics]\npreset = "les"\nriemann_solver = "HLL"\n')
    s = session(cylinder_project)
    s.refresh_presets()
    keep, error = s.preset_switch("numerics.preset", "second_order", keep=True)
    assert error is None
    changed = {c["key"]: (c["old"], c["new"]) for c in keep}
    assert changed["numerics.time_integrator"] == ("SSPRK54", "SSPRK3")
    assert changed["run.cfl"] == ("2.0", "0.5")
    assert "numerics.riemann_solver" not in changed  # kept: the input's HLL
    drop, _ = s.preset_switch("numerics.preset", "second_order", keep=False)
    assert ("numerics.riemann_solver", "HLL", "RHLL") in {(c["key"], c["old"], c["new"]) for c in drop}
    s.apply_preset("numerics.preset", "second_order", keep=False)
    assert s.doc.data["numerics"] == {"preset": "second_order"}
    view = s.refresh_presets()["numerics.preset"]
    assert (view.active, view.overrides) == ("second_order", {})


def test_choosing_a_preset_over_set_keys_offers_to_drop_them(cylinder_project: Path) -> None:
    preset_input(cylinder_project, '[numerics]\nriemann_solver = "HLL"\n')
    s = session(cylinder_project)
    view = s.refresh_presets()["numerics.preset"]
    assert view.active in (None, "high_order") and "numerics.riemann_solver" in view.overrides_for("les")
    s.apply_preset("numerics.preset", "les", keep=False)
    assert s.doc.data["numerics"] == {"preset": "les"}


def test_reverting_an_override_hands_the_key_back_to_the_preset(cylinder_project: Path) -> None:
    preset_input(cylinder_project, '[numerics]\npreset = "les"\ntime_integrator = "RK4"\n')
    s = session(cylinder_project)
    s.refresh_presets()
    s.reset_key("numerics.time_integrator")
    view = s.refresh_presets()["numerics.preset"]
    assert view.overrides == {} and view.effective["numerics.time_integrator"] == "SSPRK54"


def test_dropping_overrides_also_drops_keys_the_new_preset_leaves_unused() -> None:
    def resolve(text: str) -> dict[str, Any]:
        uses_order = 'preset = "b"' not in text
        return {"t": {"preset": "a", "x": 1, **({"order": 3} if uses_order else {})}}

    view = compute('[t]\npreset = "a"\norder = 5\n', "t.preset", ["a", "b"], resolve, lambda _: None)
    assert view.overrides_for("b") == ["t.order"]


def all_rows(s: Session) -> list[dict[str, Any]]:
    sections = [n["id"] for n in s.tree() if n["depth"] == 0]
    return [r for node in sections for g in s.properties(node)["groups"] for r in g["rows"]]


def test_only_keys_the_cases_catalog_requires_are_starred(cylinder_project: Path) -> None:
    """The general catalog marks `initialize.file` required (a restart reads it); this case does not read it."""
    s = session(cylinder_project)
    assert s.general["initialize.file"].required and "initialize.file" not in s.catalog
    assert "file" not in rows(s, "section:initialize", "initialize")  # an analytical initialize does not read it
    assert not groups(s, "section:les")["les.combustion"]["rows"][0]["required"]  # a table the case leaves out
    assert not any(r["required"] for r in groups(s, "section:les")["les.combustion"]["rows"])
    starred = {catalog_path(r["path"]) for r in all_rows(s) if r["required"]}
    assert starred, "the case's own required keys are still starred"
    for key in starred:
        info = s.catalog.get(key)
        assert info is not None and info.required, key


def test_every_entry_that_can_be_added_can_be_deleted_where_it_is_shown(cylinder_project: Path) -> None:
    """After Add, the app shows the new entry's node: that page has its Duplicate and Delete, and Delete undoes."""
    s = session(cylinder_project)
    original = s.doc.text
    adds = {
        (g["add"]["path"], t)
        for n in s.tree()
        if n["depth"] == 0
        for g in s.properties(n["id"])["groups"]
        if g["add"]
        for t in (g["add"]["types"] or [""])[:1]
    }
    assert {"triggers", "sponges", "initialize.regions", "regions"} <= {a for a, _ in adds}
    for array, type_ in sorted(adds):
        new = s.add_entry(array, type_)
        page = s.properties(s.node_of_key(new) or "")
        shown = [g["entry"] for g in page["groups"]] + [r["entry"] for g in page["groups"] for r in g["rows"]]
        assert new in shown, (array, page["id"])
        if new.startswith("regions."):
            region = s.properties(f"region:{new}")
            assert region["groups"][0]["entry"] == new
        s.delete_entry(new)
        assert not s.doc.has(new)
        assert s.doc.undo() and s.doc.has(new)
        s.set_text(original)


RESOLVE_STDERR = """warning W-FORMAT-VTU: [[write_data]] writes VTU files: set format = "vtu" to silence this.
  docs/guide/running.md#w-format-vtu
error E-INPUT: {name}: line 156: triggers[0].when: missing; this key is required here. Add when = "...".
keys that are unknown or unused with these settings (mallard check lists them all):
  line 20: initialize.rho (did you mean output.reference.rho?)
  docs/guide/input_files.md#e-input
"""


def test_when_the_input_does_not_set_up_the_preset_bar_shows_mallards_error(cylinder_project: Path) -> None:
    """The cylinder demo's unsaved text had a [[triggers]] entry without `when`: the bar said only that resolve
    "could not set this case up". It names Mallard's error, in the input as the user knows it."""
    script = cylinder_project / "fake-mallard"
    stderr = cylinder_project / "stderr.txt"
    script.write_text(f'#!/bin/sh\nsed "s/{{name}}/$3/" {stderr} >&2\nexit 1\n')
    script.chmod(0o755)
    stderr.write_text(RESOLVE_STDERR)
    real = Mallard(script)

    class Failing(FakeMallard):
        def resolve(self, input_file: Path) -> dict[str, Any] | None:
            return real.resolve(input_file)

    s = session(cylinder_project, Failing())
    view = s.refresh_presets()["numerics.preset"]
    assert view.error == (
        "mallard input resolve: E-INPUT: input.toml: line 156: triggers[0].when: missing; this key is required "
        'here. Add when = "...". (values shown are the input\'s)'
    )
    assert "scratch" not in view.to_dict()["error"]
    try:
        real.resolve(cylinder_project / "input.toml")
    except SetupError as e:
        assert str(e).startswith("E-INPUT: input.toml: line 156")
    else:
        raise AssertionError("no SetupError")


def test_a_2d_case_offers_no_key_only_3d_reads(cylinder_project: Path) -> None:
    """`write_data.boundary` and `boundary_type` are read in 3D only (the catalog's dims): mallard2d check rejects
    them as unused, so a 2D write_data entry does not offer them, not even folded away."""
    s = session(cylinder_project)
    assert s.case_dim == 2 and s.general["write_data.boundary"].dims == [3]
    page = groups(s, "el:write_data[0]")
    labels = {r["label"] for g in page.values() for r in g["rows"]}
    assert not labels & {"boundary", "boundary_type"}
    assert not any("not read" in g["title"] for g in page.values())
    for n in s.tree():
        if n["depth"] != 0 and not n["id"].startswith("el:"):
            continue
        for g in s.properties(n["id"])["groups"]:
            for r in g["rows"]:
                if r["path"] and ":" not in r["path"] and not s.applies(r["path"]):
                    assert r["set"] and r["readonly"], (n["id"], r["path"])  # only to be reset
            assert not g["add"] or s.applies(g["add"]["path"]), g["id"]
    # 2D reads forces.zone although no 2D catalog input does (dims [3]): the case's catalog read it typed
    assert s.general["forces.zone"].dims == [3] and not rows(s, "el:forces[0]", "forces[0]")["zone"]["readonly"]


def test_a_feature_whose_keys_2d_does_not_read_keeps_its_title(cylinder_project: Path) -> None:
    """Every `boundaries.wall_model` key is 3D-only in the catalog: the switch sat on a group titled
    "not read in 2D" and the table's own name was gone."""
    s = session(cylinder_project)
    page = groups(s, "el:boundaries[1]")
    model = page["boundaries[1].wall_model"]
    assert model["title"] == "wall_model" and model["feature"]["name"] == "Wall model"
    assert "boundaries[1].wall_model#unread" not in page


def test_a_3d_only_key_the_2d_input_sets_is_flagged_with_reset(cylinder_project: Path) -> None:
    text = (cylinder_project / "input.toml").read_text()
    text = text.replace('prefix = "./solut/cylinder"\n', 'prefix = "./solut/cylinder"\nboundary = "cylinder"\n', 1)
    (cylinder_project / "input.toml").write_text(text)
    s = session(cylinder_project)
    row = rows(s, "el:write_data[0]", "write_data[0]")["boundary"]
    assert row["readonly"] and row["set"] and row["severity"] == "warning"
    assert "does not read boundary" in row["error"]
    s.reset_key("write_data[0].boundary")
    assert "boundary" not in s.doc.data["write_data"][0]


def run_rows_with_dt(s: Session) -> dict[str, dict[str, Any]]:
    """The run page with dt the alternative in use (cfl, which the input sets, cleared)."""
    s.pick_alternative("run", 0, 1, clear=True)
    return every_row(s, "section:run")


def test_an_unset_key_without_a_default_reads_not_set_not_a_value(cylinder_project: Path) -> None:
    run = run_rows_with_dt(session(cylinder_project))
    # The catalog's -1 sentinel is no default: the run has no wall-time limit
    wall = run["t_wall_stop"]
    assert (wall["placeholder"], wall["unset"]) == ("not set: disabled", "not set: disabled")
    assert "-1" not in run["t_wall_stop"]["help"]["default"]
    # No default and no description: no claim about what Mallard does (it derives dt from cfl)
    assert (run["dt"]["placeholder"], run["dt"]["unset"]) == ("not set", "not set")
    assert "disabled" not in run["dt"]["help"]["default"]
    assert (run["n_steps"]["placeholder"], run["n_steps"]["unset"]) == ("0", "")


def test_an_unset_key_its_description_calls_automatic_reads_automatic(cylinder_project: Path) -> None:
    dt = fixture_json("general_keys.json")["keys"]["run.dt"]
    auto = {"run.dt": {**dt, "description": "Time step; chosen from cfl if omitted"}}
    run = run_rows_with_dt(session(cylinder_project, ExtraCatalog(auto)))
    assert (run["dt"]["placeholder"], run["dt"]["unset"]) == ("not set: automatic", "not set: automatic")


# Run limits as Mallard's catalog states them since #1400: no default, and what leaving them out means
UNSET_KEYS = {
    "run.t_wall_stop": {"type": "number", "dimension": "time (s)", "dims": [2, 3], "unset": "no wall-clock limit"},
    "run.n_steps": {"type": "integer", "dims": [2, 3], "unset": "no step limit"},
}


def test_an_unset_key_reads_what_the_catalog_says_leaving_it_out_means(cylinder_project: Path) -> None:
    fake = FakeMallard()
    fake.key_entries = UNSET_KEYS
    run = every_row(session(cylinder_project, fake), "section:run")
    assert run["t_wall_stop"]["placeholder"] == "not set: no wall-clock limit"
    assert (run["t_wall_stop"]["help"]["default"], run["t_wall_stop"]["help"]["unset"]) == ("", "no wall-clock limit")
    assert run["n_steps"]["placeholder"] == "not set: no step limit"
    assert (run["step_queue"]["placeholder"], run["step_queue"]["unset"]) == ("3", "")


def test_a_catalog_stating_unset_drops_the_guesses_for_older_catalogs(cylinder_project: Path) -> None:
    dt = {
        "type": "number",
        "dimension": "time (s)",
        "dims": [2, 3],
        "description": "Time step; chosen from cfl if omitted",
    }
    fake = FakeMallard()
    fake.key_entries = {**UNSET_KEYS, "run.dt": dt}
    run = run_rows_with_dt(session(cylinder_project, fake))
    assert (run["dt"]["placeholder"], run["dt"]["unset"]) == ("not set", "not set")


def selector_of(page: dict[str, Any]) -> list[dict[str, Any]]:
    return [r["oneof"] for g in page.values() for r in g["rows"] if r["widget"] == "oneof"]


def test_keys_mallard_takes_one_of_are_one_selector_named_by_mallards_keys(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    g = groups(s, "section:run")
    labels = [r["label"] for r in g["run"]["rows"]]
    assert not any(" or " in t for t in [x["title"] for x in g.values()])  # no group of its own, no coined title
    (selector,) = selector_of(g)
    assert selector["labels"] == ["cfl", "dt"] and selector["active"] == 0
    assert "cfl" in labels and "dt" not in labels  # the unused one is left out, not folded away
    assert labels.index("cfl") == labels.index("") + 1
    # Switching away from the one in use asks first: it would clear cfl
    assert not s.pick_alternative("run", 0, 1)
    assert "cfl" in s.doc.data["run"]
    # Setting a key of the unused one makes it the one in use, and offers to clear the other, still shown
    s.set_value("run.dt", "0.001")
    (selector,) = selector_of(groups(s, "section:run"))
    assert selector["active"] == 1 and selector["conflict"] == ["run.cfl"]
    assert {"cfl", "dt"} <= set(rows(s, "section:run", "run"))
    assert s.pick_alternative("run", 0, 1, clear=True)
    assert s.doc.data["run"]["dt"] == 0.001 and "cfl" not in s.doc.data["run"]
    (selector,) = selector_of(groups(s, "section:run"))
    assert not selector["conflict"] and "cfl" not in rows(s, "section:run", "run")


def test_write_datas_region_and_regions_are_one_choice(cylinder_project: Path) -> None:
    """`regions` is "instead of `region`: a list of regions": a list of cut planes is not a table of their keys
    beside `region`, nor an inline region a group beside an empty `regions`."""
    s = session(cylinder_project)
    wake = groups(s, "el:write_data[3]")
    region_sel = [x for x in selector_of(wake) if "regions" in x["labels"]]
    assert region_sel and region_sel[0]["labels"] == ["region", "regions"]
    assert region_sel[0]["labels"][region_sel[0]["active"]] == "regions"
    assert "write_data[3].region" not in wake and "write_data[3].regions[0]" in wake
    near = groups(s, "el:write_data[2]")
    sel = next(x for x in selector_of(near) if "regions" in x["labels"])
    assert sel["labels"][sel["active"]] == "region"
    assert "write_data[2].region" in near and not any(k.startswith("write_data[2].regions") for k in near)


def test_a_catalog_stating_alternatives_is_followed(cylinder_project: Path) -> None:
    """Mallard #1487 states a table's `alternatives`: they are used where the GUI has none of its own."""
    extra = {"sponges": {"alternatives": [{"keys": [["strength"], ["T"]], "required": False}]}}
    s = session(cylinder_project, ExtraCatalog(extra))
    s.add_entry("sponges", "")
    page = groups(s, "el:sponges[0]")
    assert [x["labels"] for x in selector_of(page)] == [["strength", "T"]]


def test_an_edit_sets_the_case_up_once_and_a_value_edit_reuses_the_preset_row(cylinder_project: Path) -> None:
    """Each setup reads the whole mesh: on a large case one takes minutes, so an edit must not start three."""
    preset_input(cylinder_project, '[numerics]\npreset = "les"\nriemann_solver = "RHLL"\n')
    m = FakeMallard()
    s = session(cylinder_project, m)
    s.refresh_presets()
    m.setups.clear()
    m.key_entries = {"numerics.riemann_solver": {"type": "string", "description": "from the check's setup"}}
    s.set_value("numerics.riemann_solver", "HLL")
    s.refresh_presets()
    s.check()
    assert m.setups == ["check"]  # no `list keys` of the input, no Preset row: the row's keys are the same
    assert s.info("numerics.riemann_solver").description == "from the check's setup"  # type: ignore[union-attr]
    assert s.presets["numerics.preset"].overrides == {"numerics.riemann_solver": "HLL"}
    s.set_value("numerics.time_integrator", "RK4")  # a key set anew: the row may change
    view = s.refresh_presets()["numerics.preset"]
    assert m.setups == ["check", "preset line"]
    assert view.overrides == {"numerics.riemann_solver": "HLL", "numerics.time_integrator": "RK4"}


# Values naming models from the literature, with the theory section of each (Mallard's catalog `models`)
RIEMANN_MODELS = {
    "numerics.riemann_solver": {
        "type": "string",
        "default": '"HLLC"',
        "values": ["HLL", "HLLC", "RHLL", "Roe", "Rusanov"],
        "models": {
            "HLLC": {"docs": "docs/theory/fluxes.md#hllc", "cite": "Toro, Spruce & Speares 1994"},
            "Roe": {"docs": "docs/theory/fluxes.md#roe"},
            "Rusanov": {"docs": "https://elsewhere.example/#rusanov"},
        },
    }
}


def test_a_choice_of_models_links_each_to_its_theory_section_on_the_website(cylinder_project: Path) -> None:
    fake = FakeMallard()
    fake.key_entries = RIEMANN_MODELS
    row = every_row(session(cylinder_project, fake), "section:numerics")["riemann_solver"]
    assert row["models"]["HLLC"]["url"] == "https://matthewbonanni.github.io/mallard/docs/theory/fluxes/#hllc"
    assert row["models"]["HLLC"]["tip"].startswith("HLLC: Toro, Spruce & Speares 1994\n")
    assert row["models"]["Roe"] == {
        "url": "https://matthewbonanni.github.io/mallard/docs/theory/fluxes/#roe",
        "tip": "Roe\nIts formulation in the theory manual (theory/fluxes), on the Mallard website",
        "cite": "",
    }
    assert "Rusanov" not in row["models"]  # only docs paths of the repository


def test_site_urls_follow_mkdocs_directory_urls() -> None:
    assert site_url("docs/theory/index.md#notation") == "https://matthewbonanni.github.io/mallard/docs/theory/#notation"
    assert site_url("docs/guide/les.md") == "https://matthewbonanni.github.io/mallard/docs/guide/les/"


# An array of accepted values that says what each does and costs (Mallard's catalog `value_notes`)
PARTICLE_FORCES = {
    "particles": {"case": True, "dims": [2, 3]},
    "particles.type": {
        "case": True,
        "type": "string",
        "values": ["tracer", "solid"],
        "value_notes": {"solid": {"summary": "Spheres", "cost": "moderate", "cost_why": "drag per particle"}},
    },
    "particles.forces": {
        "case": True,
        "type": "array",
        "default": "[]",
        "values": ["added_mass", "basset_history", "pressure_gradient", "saffman_lift"],
        "value_notes": {
            "basset_history": {"summary": "History force", "cost": "expensive", "cost_why": "29 vectors per particle"},
            "pressure_gradient": {"summary": "Pressure gradient", "cost": "cheap", "cost_why": "reads the gradient"},
            "saffman_lift": {"summary": "Shear lift", "cost": "lavish", "cost_why": "not a tier"},
        },
    },
}


def forces_session(project: Path, forces: list[Any] | None) -> Session:
    fake = FakeMallard()
    fake.key_entries = PARTICLE_FORCES
    s = Session(project, fake)  # type: ignore[arg-type]
    s.doc.set("particles.type", "solid")
    if forces is not None:
        s.doc.set("particles.forces", forces)
    s.doc.commit()
    s.refresh_catalog()
    s.check()
    return s


def test_an_array_of_accepted_values_is_a_box_per_value_with_what_it_does_and_costs(cylinder_project: Path) -> None:
    s = forces_session(cylinder_project, None)
    row = every_row(s, "section:particles")["forces"]
    assert row["widget"] == "checks"
    assert [(c["value"], c["on"]) for c in row["checks"]] == [
        ("added_mass", False),
        ("basset_history", False),
        ("pressure_gradient", False),
        ("saffman_lift", False),
    ]
    assert row["notes"]["basset_history"] == {
        "summary": "History force",
        "cost": "expensive",
        "why": "29 vectors per particle",
    }
    assert row["notes"]["saffman_lift"] == {"summary": "Shear lift", "cost": "", "why": ""}  # no tier it knows
    assert "added_mass" not in row["notes"]
    s.set_choice("particles.forces", "pressure_gradient", True)
    s.set_choice("particles.forces", "basset_history", True)
    assert s.doc.get("particles.forces") == ["pressure_gradient", "basset_history"]
    s.set_choice("particles.forces", "pressure_gradient", False)
    assert s.doc.get("particles.forces") == ["basset_history"]
    s.set_choice("particles.forces", "basset_history", False)
    assert not s.doc.has("particles.forces")  # none left: back to the default


def test_a_value_the_catalog_does_not_list_stays_on_so_it_can_be_taken_out(cylinder_project: Path) -> None:
    s = forces_session(cylinder_project, ["lift", "added_mass"])
    row = every_row(s, "section:particles")["forces"]
    assert row["checks"][0] == {"value": "added_mass", "on": True, "unknown": False}
    assert row["checks"][-1] == {"value": "lift", "on": True, "unknown": True}
    s.set_choice("particles.forces", "lift", False)
    assert s.doc.get("particles.forces") == ["added_mass"]


def test_an_array_without_accepted_values_or_of_other_values_stays_toml(cylinder_project: Path) -> None:
    s = forces_session(cylinder_project, [["added_mass"]])
    assert every_row(s, "section:particles")["forces"]["widget"] == "toml"
    assert KeyInfo("x", type="array").widget == "toml"
    assert KeyInfo("x", type="string", values=["a", "b"]).widget == "select"


def test_a_table_leads_with_its_name_and_type(cylinder_project: Path) -> None:
    """The keys were alphabetical: a boundary's type sat between p and u, face_reconstruction's under 15 others."""
    s = session(cylinder_project)
    boundary = [r["label"] for r in groups(s, "el:boundaries[1]")["boundaries[1]"]["rows"]]
    assert boundary[:2] == ["name", "type"]
    reconstruction = groups(s, "section:numerics")["numerics.face_reconstruction"]["rows"]
    assert reconstruction[0]["label"] == "type"


def test_a_subsection_header_carries_its_catalog_text_and_one_without_none(cylinder_project: Path) -> None:
    entry = {**fixture_json("general_keys.json")["keys"]["les.combustion"], "description": "Flame-turbulence closure"}
    page = groups(session(cylinder_project, ExtraCatalog({"les.combustion": entry})), "section:les")
    assert page["les.combustion"]["help"] == {
        "path": "les.combustion",
        "description": entry["description"],
        "when": "",
        "reference": "",
        "description_html": entry["description"],
    }
    assert page["les"]["help"] == {}


def test_the_key_help_links_the_reference_and_says_nothing_empty(cylinder_project: Path) -> None:
    """Mallard #1622's `docs` opens the key's section of the reference; a key read in both dimensions, without a
    default, or required says no "2D & 3D", "default none" or "default required"."""
    general = fixture_json("general_keys.json")["keys"]
    described = "(`restart`, with `compression`) Cells per [chunk](docs/input.md#x) <b>"
    extra = {
        "write_data.chunk_cells": {
            **general["write_data.chunk_cells"],
            "docs": "docs/input.md#write_data",
            "description": described,
        }
    }
    s = session(cylinder_project, ExtraCatalog(extra))
    wd = rows(s, "el:write_data[0]", "write_data[0]")
    chunk = wd["chunk_cells"]["help"]
    assert chunk["reference"] == "https://matthewbonanni.github.io/mallard/docs/input/#write_data"
    assert (chunk["default"], chunk["dims"], chunk["required"]) == ("", "", False)
    # The reference's Markdown: code as code, links as their text, anything else escaped
    assert chunk["description"] == "(restart, with compression) Cells per chunk <b>"
    assert (
        chunk["description_html"] == "(<code>restart</code>, with <code>compression</code>) Cells per chunk &lt;b&gt;"
    )
    fields = wd["fields"]["help"]
    assert (fields["default"], fields["required"], fields["reference"]) == ("", True, "")


def test_a_boundarys_local_coordinate_keys_sit_with_origin_and_toward(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    pages = [g["title"] for g in s.properties("zone:farfield")["groups"]]
    page = groups(s, "zone:farfield")
    coords = next(g for g in page.values() if g["title"] == "Local coordinates")  # Mallard's name for them
    assert [r["label"] for r in coords["rows"]] == ["origin", "toward", "corners", "walls"]
    condition = rows(s, "zone:farfield", 'boundaries[name = "farfield"]')
    assert not {"origin", "toward", "corners", "walls"} & set(condition)
    assert pages.index("wall_model") < pages.index("Tables") == pages.index("Local coordinates") - 1, pages


def test_a_2d_boundary_offers_no_3d_local_coordinate(cylinder_project: Path) -> None:
    """Mallard #1622: `corners` and `toward` are 3D only (`dims: [3]`)."""
    general = fixture_json("general_keys.json")["keys"]
    only_3d = {k: {**general[f"boundaries.{k}"], "dims": [3]} for k in ("corners", "toward")}
    s = session(cylinder_project, ExtraCatalog({f"boundaries.{k}": v for k, v in only_3d.items()}))
    coords = next(g for g in groups(s, "zone:farfield").values() if g["title"] == "Local coordinates")
    assert [r["label"] for r in coords["rows"]] == ["origin", "walls"]


def test_a_boundarys_data_tables_say_what_they_are(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    tables = groups(s, "zone:farfield")['boundaries[name = "farfield"].data']
    assert tables["title"] == "Tables" and "CSV" in tables["empty"] and "boundaries" not in tables["empty"]


class SmagorinskyCase(FakeMallard):
    """A case of `les.model = "smagorinsky"`: its catalog gives that model's `C`; the general catalog's
    per-dimension default is the one an example of another model recorded."""

    def _keys(self, input_file: Path | None) -> dict[str, Any]:
        data = super()._keys(input_file)
        if input_file is not None:
            data["keys"]["les.C"] = {"set": False, "type": "number", "default": "0.17"}
        return data


def test_a_cases_own_default_wins_over_the_general_per_dimension_one(cylinder_project: Path) -> None:
    s = session(cylinder_project, SmagorinskyCase())
    s.set_value("les.model", "smagorinsky")
    s.refresh_catalog()
    c = rows(s, "section:les", "les")["C"]
    assert (c["placeholder"], c["help"]["default"]) == ("0.17", "0.17")


class FailingInput(FakeMallard):
    """A build whose `list keys` of the input fails once `fail` is set (an error elsewhere in the input)."""

    def __init__(self, extra: dict[str, dict[str, Any]] | None = None) -> None:
        super().__init__()
        self.fail = False
        self.extra_keys = extra or {}

    def list_keys(self, input_file: Path | None = None) -> tuple[dict[str, KeyInfo] | None, list[Any]]:
        if input_file is not None and self.fail:
            return None, []
        if input_file is None and self.extra_keys:
            data = fixture_json("general_keys.json")
            for k, v in self.extra_keys.items():
                data["keys"][k] = {**data["keys"].get(k, {}), **v}
            return parse_catalog(data), []
        return super().list_keys(input_file)


def boundary_labels(s: Session, zone: str) -> set[str]:
    return {r["label"] for g in s.properties(f"zone:{zone}")["groups"] for r in g["rows"] if r["label"]}


def test_an_error_elsewhere_keeps_each_boundarys_own_keys(cylinder_project: Path) -> None:
    fake = FailingInput()
    s = session(cylinder_project, fake)
    before = boundary_labels(s, "farfield")
    assert "q" not in before
    fake.fail = True
    s.set_value("les.model", "smagorinsky")
    s.refresh_catalog()
    assert s.catalog_stale
    assert boundary_labels(s, "farfield") == before


def test_a_failing_input_shows_a_boundary_the_keys_of_its_type_from_the_catalogs_for_types(
    cylinder_project: Path,
) -> None:
    """Mallard #1487's `for_types`: a farfield reads no `q` (heat-flux walls) and has no `wall_model` (walls),
    whatever the rest of the input says; `required_for` makes `q` required only on heat-flux walls."""
    walls = ["wall_adiabatic", "wall_heat_flux", "wall_isothermal"]
    extra = {
        "boundaries.q": {"for_types": ["wall_heat_flux"], "required_for": ["wall_heat_flux"]},
        "boundaries.wall_model": {"for_types": walls},
        "boundaries.mdot": {"for_types": ["inlet_mass_flow"]},
        "boundaries.u": {"for_types": ["farfield", "inlet_state", "dirichlet", *walls]},
    }
    fake = FailingInput(extra)
    fake.fail = True
    s = session(cylinder_project, fake)
    page = groups(s, "zone:farfield")
    labels = {r["label"] for g in page.values() for r in g["rows"] if r["label"]}
    assert "u" in labels and not labels & {"q", "mdot"}
    assert not any(g["id"].endswith(".wall_model") for g in page.values())
    assert not s.required('boundaries[name = "farfield"].q')


def test_each_write_data_entry_offers_the_surface_fields_its_region_can_write(cylinder_project: Path) -> None:
    s = session(cylinder_project)

    def unavailable(entry: int) -> dict[str, str]:
        cat = s.field_catalog(f"write_data[{entry}].fields")
        assert cat is not None
        return {f.name: f.unavailable for f in cat.fields if f.name in ("MASS_FLUX", "CF")}

    assert unavailable(0) == {  # the whole mesh
        "MASS_FLUX": "needs a region of faces (a boundary zone, a surface); this entry writes the whole mesh",
        "CF": "needs a wall zone as region; this entry writes the whole mesh",
    }
    assert unavailable(1) == {"MASS_FLUX": "", "CF": ""}  # zone cylinder, a wall
    near_wake = unavailable(2)  # a rectangle: cells
    assert near_wake["MASS_FLUX"].endswith("this entry: its region covers cells, not faces")
    assert unavailable(3) == {"MASS_FLUX": "", "CF": ""}  # cut planes the check does not describe: not told


class LesCase(FakeMallard):
    """A case of `[les]` whose setup reads its keys but neither `combustion` (no reacting mixture) nor `Sc_t`
    (no species), as Mallard's case catalog reports a non-reacting LES."""

    def _keys(self, input_file: Path | None) -> dict[str, Any]:
        data = super()._keys(input_file)
        if input_file is None:
            data["keys"]["les.combustion"]["when"] = "with a reacting viscous mixture"
        elif "[les]" in input_file.read_text():
            data["keys"]["les"] = {"set": True}
            for k in ("C", "Pr_t", "model", "dynamic", "filter_width", "gradients"):
                data["keys"][f"les.{k}"] = {"set": k == "model"}
        return data


def test_a_key_the_case_does_not_read_is_left_out_and_a_feature_says_why(cylinder_project: Path) -> None:
    """Unread keys were once greyed rows; they are left out, as keys of another type are, unless set."""
    s = session(cylinder_project, LesCase())
    s.set_value("les.model", "smagorinsky")
    s.refresh_catalog()
    page = groups(s, "section:les")
    combustion = page["les.combustion"]["feature"]
    assert combustion["unavailable"] == "not read in this case; applies with a reacting viscous mixture"
    shown = rows(s, "section:les", "les")
    assert "Sc_t" not in shown and not shown["C"]["unread"]
    s.set_value("les.Sc_t", "0.7")
    sc = rows(s, "section:les", "les")["Sc_t"]
    assert sc["unread"] == "not read with this case's settings" and "does not apply" in sc["error"]


def test_no_page_titles_a_group_in_capitals(cylinder_project: Path) -> None:
    """Titles are Mallard's names or sentence case, as the table groups' are; never coined capitals ("ZONE")."""
    s = session(cylinder_project)
    titles = {g["title"] for n in s.tree() for g in s.properties(n["id"])["groups"]}
    assert {"Boundary condition", "Zone", "Zones", "Shape", "On the mesh", "Used by", "[regions]"} <= titles
    assert not [t for t in titles if t.isupper()]


def test_a_table_leads_with_the_model_its_other_keys_depend_on(cylinder_project: Path) -> None:
    """`les.C`'s default and what 2D accepts follow `les.model`: it comes first, not after the constants."""
    s = session(cylinder_project)
    s.set_value("les.model", "wale")
    assert next(iter(rows(s, "section:les", "les"))) == "model"


def test_an_inline_region_takes_its_keys_shapes_as_a_named_one(cylinder_project: Path) -> None:
    """A region is the same wherever it is written: `write_data.region.center` is a point in a length, as
    `regions.<name>.center` is, though the reference describes only the named form."""
    s = session(cylinder_project)
    region = rows(s, "el:write_data[2]", "write_data[2].region")
    assert region["center"]["widget"] == region["size"]["widget"] == "vector"
    assert region["center"]["vector"]["values"] == ["3.0", "0.0"]
    assert s.info("write_data[2].region.edge").dimension == "length (m)"


def test_a_region_the_entry_leaves_out_is_a_dropdown_of_the_cases_regions(cylinder_project: Path) -> None:
    """It was once a nested table offering a type; a region is named from the case's, or made with "New region…"."""
    s = session(cylinder_project)
    region = rows(s, "el:write_data[0]", "write_data[0]")["region"]
    assert (region["widget"], region["new"], region["reference"]) == ("select", "regions", "regions")
    s.set_value("regions.box", '{type = "rectangle", center = [0.5, 0.25], size = [1.0, 0.5]}')
    notes = rows(s, "el:write_data[0]", "write_data[0]")["region"]["option_notes"]
    assert notes["box"] == "rectangle 0–1 × 0–0.5"


def test_add_writes_an_entry_at_once_with_sensible_values_and_flags_what_is_left(cylinder_project: Path) -> None:
    """Add once asked for the required keys in a dialog first: it now writes the entry with the values Mallard's
    own messages suggest, and its page flags the required keys still unset, in plain words."""
    s = session(cylinder_project)
    new = s.add_entry("write_data")
    assert {k: s.doc.get(new)[k] for k in ("fields", "interval")} == {"fields": ["RHO", "U", "P"], "interval": 100}
    assert s.doc.get(s.add_entry("forces"))["zone"] == "cylinder"  # the case's one wall
    trigger = s.add_entry("triggers")
    assert s.doc.get(trigger) == {}
    s.check()
    shown = rows(s, f"el:{trigger}", trigger)
    assert (shown["when"]["missing"], shown["do"]["missing"]) == (
        "Write the condition, e.g. t > 0.5",
        "Choose what to do once the condition holds",
    )
    assert shown["name"]["missing"] == ""


def test_add_names_entries_in_plain_words_from_the_catalog_where_it_has_one_line(cylinder_project: Path) -> None:
    """The menu once listed [[write_data]] and [[forces]] alone."""
    long = (
        "Samples of the solution on a geometry (points), or reductions over a region, every `interval` steps or"
        " `time_interval` of time. Setup locates them."
    )
    extra = {
        "write_data": {"type": "array", "form": "array", "description": "Snapshots of the solution (one series)."},
        "probes": {"type": "array", "form": "array", "description": long},
    }
    s = session(cylinder_project, ExtraCatalog(extra))
    assert s.entry_kind("write_data") == ("Field snapshots", "Snapshots of the solution")
    assert s.entry_kind("probes") == ("Probe", "Samples of the solution on a geometry, or reductions over a region")
    assert s.entry_kind("forces")[0] == "Forces on a boundary"


def test_a_named_table_of_values_edits_its_entries_and_adds_one_by_name(cylinder_project: Path) -> None:
    """`[[boundaries.data]] units = {n_m = "mm"}`: its entries are values under names the input chooses. They once
    showed as bare links with no value, and Add wrote a table (`units_1 = {n_m = "..."}`) that Mallard rejects."""
    s = session(cylinder_project, ExtraCatalog({"boundaries.data.units": {"dims": [2], "form": "named"}}))
    s.add_entry('boundaries[name = "farfield"].data', values={"name": "wall", "file": "w.csv"})
    units = 'boundaries[name = "farfield"].data[0].units'
    s.doc.set(f"{units}.n_m", "mm")
    shown = rows(s, "zone:farfield", units)["n_m"]
    assert (shown["value"], shown["readonly"], shown["entry"]) == ("mm", False, f"{units}.n_m")
    with pytest.raises(ValueError, match="Name the entry"):
        s.add_named_value(units, " ", "degC")
    new = s.add_named_value(units, "T", "degC")
    assert s.doc.get(units) == {"n_m": "mm", "T": "degC"}
    with pytest.raises(ValueError, match="already set"):
        s.add_entry(units, values={"name": "T", "value": "K"})
    s.set_value(new, "K")
    assert s.doc.get(new) == "K"

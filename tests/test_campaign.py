"""Campaigns: the campaign file edited as a document with the form of Mallard's key catalog, Mallard's errors
placed at their keys, and the points, results and refinement studies of `mallard campaign` (answers captured from
a real build in tests/fixtures/campaign/)."""

from __future__ import annotations

import asyncio
import itertools
import json
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from trame.app import get_server

from mallard_gui.campaign import (
    CampaignDoc,
    Catalog,
    convergence_rows,
    convergence_series,
    event_text,
    find_campaigns,
    point_rows,
    problems,
    results_series,
)
from mallard_gui.mallard import Mallard
from mallard_gui.plots import Curve, line_plot
from mallard_gui.session import Session
from mallard_gui.ui.app import App

from .conftest import CAMPAIGNS, FakeMallard, campaign_fixture

_names = itertools.count()


CATALOG = Catalog.from_json(json.loads((CAMPAIGNS / "keys.json").read_text(encoding="utf-8")))


@pytest.fixture
def project(cylinder_project: Path) -> Path:
    shutil.copy(CAMPAIGNS / "re_sweep.toml", cylinder_project / "re_sweep.toml")
    return cylinder_project


# The document


def test_edits_keep_the_files_comments_and_write_tables_inline(project: Path) -> None:
    """The file is the user's: a form edit must not drop its comments or turn `set = {...}` into a [axis.set]
    table that the guide never writes."""
    doc = CampaignDoc(project / "re_sweep.toml", CATALOG)
    doc.set("axis:0", "values", "[50, 100, 200]")
    doc.set_pairs("axis:0", "set", [("physics.mu", "0.2 / Re"), ("run.t_stop", "150.0")])
    doc.set("run", "threads", "")
    doc.save()
    text = (project / "re_sweep.toml").read_text()
    assert "# U = 0.2 and D = 1, so mu = U D / Re" in text
    assert "# The lift's frequency f, as St = f D / U" in text
    assert 'set = {"physics.mu" = "0.2 / Re", "run.t_stop" = 150.0}' in text
    assert "values = [50, 100, 200]" in text
    assert "threads" not in text and "concurrency = 2" in text
    assert doc.undo() and "threads = 1" in doc.text


def test_switching_an_axis_to_a_range_keeps_its_bounds(project: Path) -> None:
    """A product design needs n with a range (Mallard refuses one without), a sampled design refuses it."""
    doc = CampaignDoc(project / "re_sweep.toml", CATALOG)
    doc.set_mode("axis:0", "range")
    axis = doc.data["axis"][0]
    assert (axis["range"], axis["n"], "values" in axis) == ([60, 160], 5, False)
    doc.set_mode("axis:0", "values")
    assert doc.data["axis"][0]["values"] == [60, 160] and "n" not in doc.data["axis"][0]
    doc.set("design", "type", "sobol")
    doc.set("design", "n", "8")
    doc.set_mode("axis:0", "range")
    assert "n" not in doc.data["axis"][0]


def test_keys_another_launcher_reads_are_flagged_with_the_catalogs_condition(project: Path) -> None:
    """The catalog says threads, ranks, mpirun and args are the local launcher's, script the schedulers'."""
    doc = CampaignDoc(project / "re_sweep.toml", CATALOG)
    local = {r["key"]: r["off"] for r in doc.rows("run")}
    assert local["threads"] == "" and local["script"] == 'applies when run.launcher = "slurm", "pbs" or "kubernetes"'
    doc.set("run", "launcher", "slurm")
    slurm = {r["key"]: r["off"] for r in doc.rows("run")}
    assert all(slurm[k] == 'applies when run.launcher = "local"' for k in ("threads", "ranks", "mpirun", "args"))
    assert slurm["script"] == "" and slurm["container_root"] == 'applies when run.launcher = "kubernetes"'


def test_the_form_is_the_catalogs(project: Path) -> None:
    """Keys, defaults and choices come from Mallard's catalog; a key that goes with another key not set (n with a
    range, quick with a template) or whose alternative is set (template beside base) is left out."""
    doc = CampaignDoc(project / "re_sweep.toml", CATALOG)
    general = {r["key"]: r for r in doc.rows("general")}
    assert "template" not in general and "quick" not in general and general["directory"]["default"] == "points"
    axis = {r["key"]: r for r in doc.rows("axis:0")}
    assert "range" not in axis and "n" not in axis and "spacing" not in axis
    assert axis["kind"]["choices"] == ["parameter", "mesh", "time"] and axis["set"]["kind"] == "pairs"
    design = {r["key"]: r["off"] for r in doc.rows("design")}
    assert design["seed"] == 'applies when design.type = "latin-hypercube"'
    run = {r["key"]: r for r in doc.rows("run")}
    assert run["poll"]["default"] == "0.2 (local), 15.0 (slurm, pbs, kubernetes)" and run["poll"]["kind"] == "number"
    doc.set_mode("axis:0", "range")
    axis = {r["key"]: r for r in doc.rows("axis:0")}
    assert "values" not in axis and axis["n"]["off"] == "" and axis["spacing"]["default"] == "linear"


def test_only_campaign_files_are_listed(project: Path) -> None:
    (project / "notes.toml").write_text('title = "not a campaign"\n')
    (project / ".re_sweep.gui-check-0.toml").write_text((project / "re_sweep.toml").read_text())
    assert [p.name for p in find_campaigns(project)] == ["re_sweep.toml"]


# Mallard's errors, placed as `mallard-campaign-error` names them


@pytest.mark.parametrize(
    ("section", "key", "node", "field", "text"),
    [
        ("axis[0]", "range", "axis:0", "range", "low must be below high"),
        ("run", "launcher", "run", "launcher", "low must be below high"),
        ("", "base", "general", "base", "low must be below high"),
        ("qoi[1]", "value", "qoi:1", "value", "low must be below high"),
        ("axis[0].set", "boundaries[inlet].u", "axis:0", "set", "boundaries[inlet].u: low must be below high"),
        ("axis", None, "axes", "", "low must be below high"),
        (None, None, "", "", "low must be below high"),
    ],
)
def test_an_error_is_placed_at_the_key_it_names(
    section: str | None, key: str | None, node: str, field: str, text: str
) -> None:
    error = {
        "errors": [{"file": "c.toml", "section": section, "key": key, "line": 4, "message": "low must be below high"}]
    }
    (problem,) = problems(error)
    assert (problem.section, problem.key, problem.text, problem.line) == (node, field, text, 4)


# Points, results and convergence


def test_points_take_values_and_t_stop_from_the_plan_and_progress_from_the_drivers_events(tmp_path: Path) -> None:
    """Every point of the dry-run plan is a row before anything is written: its axis values, solver keys and
    t_stop; its state from status; a running point's newest progress event moves its bar."""
    plan = campaign_fixture("re_sweep.plan.json", tmp_path)
    rows = point_rows(None, plan, ["Re"])
    assert [r["values"] for r in rows] == [["60"], ["80"], ["100"], ["130"], ["160"]]
    assert {r["status"] for r in rows} == {"pending"} and rows[0]["settings"][0]["k"] == "physics.mu"
    status = campaign_fixture("re_sweep.status_mid.json", tmp_path)
    rows = point_rows(status, plan, ["Re"])
    t = status["points"][0]["t"]
    assert rows[0]["progress"] == round(100 * t / 200.0, 1) and rows[-1]["progress"] == 0.0
    live = {"Re-60": {"type": "progress", "point": "Re-60", "step": 12000, "t": 190.0, "wall": 30.0}}
    assert point_rows(status, plan, ["Re"], live)[0]["progress"] == 95.0
    assert point_rows(status, None, ["Re"])[2]["values"] == ["100"]  # status rows carry the values too


def test_the_drivers_lines_are_its_events_as_mallard_prints_them() -> None:
    assert event_text({"type": "started", "point": "Re-60", "attempt": 2, "restart": "latest"}) == (
        "started  Re-60 (attempt 2, from latest)"
    )
    assert event_text({"type": "failed", "point": "Re-60", "outcome": "diverged", "reason": "NaN"}) == (
        "failed   Re-60: diverged (NaN)"
    )
    assert event_text({"type": "progress", "point": "Re-60", "t": 1.0}) is None


def test_results_are_one_curve_per_value_of_the_other_axis_along_x(tmp_path: Path) -> None:
    data = campaign_fixture("mesh_study.results.json", tmp_path)
    s = results_series(data, "h", "rho2", "amplitude")
    assert [c.label for c in s.curves] == ["amplitude = 0.1", "amplitude = 0.2"]
    assert all(list(c.x) == [0.25, 0.5, 1.0] for c in s.curves)
    sweep = results_series(campaign_fixture("re_sweep.results.json", tmp_path), "Re", "Cd")
    cd = {r["Re"]: r for r in campaign_fixture("re_sweep.results.json", tmp_path)["rows"]}
    assert sweep.errors[0] == [cd[re]["Cd_ci"] for re in sweep.curves[0].x]


def test_a_convergence_group_plots_its_values_and_the_extrapolated_value_at_zero(tmp_path: Path) -> None:
    data = campaign_fixture("mesh_study.conv.json", tmp_path)
    rows = convergence_rows(data)
    rho2 = next(q for q in rows[0]["quantities"] if q["name"] == "rho2")
    assert (rows[0]["group"], rho2["order"], rho2["gci"], rho2["behavior"]) == (
        "amplitude = 0.1",
        "2.16",
        "0.00223%",
        "monotonic",
    )
    curves, markers = convergence_series(data, "amplitude-0.2", "rho2")
    assert list(curves[0].x) == [1.0, 0.5, 0.25] and markers == [False, True]
    assert list(curves[1].x) == [0.0] and curves[1].y[0] == pytest.approx(1.0099987, abs=1e-6)


def test_error_bars_widen_the_plots_range() -> None:
    """A bar beyond every value must not be clipped by the frame."""
    plain = line_plot([Curve("Cd", [1, 2], [1.0, 1.1])], "Re", "Cd")
    bars = line_plot([Curve("Cd", [1, 2], [1.0, 1.1])], "Re", "Cd", errors=[[0.5, 0.0]])
    assert ">0.5<" not in plain and ">0.5<" in bars and bars.count("<path stroke=") == 1


# The page


@pytest.fixture
def loop() -> Iterator[asyncio.AbstractEventLoop]:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    yield loop
    for task in asyncio.all_tasks(loop):
        task.cancel()
    loop.run_until_complete(asyncio.sleep(0))
    loop.close()
    asyncio.set_event_loop(None)


def make_app(project: Path, mallard: FakeMallard) -> App:
    a = App(Session(project, mallard), get_server(f"campaign-{next(_names)}", client_type="vue3"))  # type: ignore[arg-type]
    a.ctrl.view_update = lambda: None
    return a


def settle(loop: asyncio.AbstractEventLoop, app: App) -> None:
    while pending := [t for t in app._tasks if not t.done() and t is not app.campaign_page._poll_task]:
        loop.run_until_complete(asyncio.wait(pending))


def test_an_unsaved_edit_is_checked_from_a_copy_and_its_error_shown_at_its_key(
    project: Path, loop: asyncio.AbstractEventLoop
) -> None:
    mallard = FakeMallard()
    mallard.campaigns.errors["values = []"] = ("axis[0]", "values", "is empty")
    app = make_app(project, mallard)
    page, s = app.campaign_page, app.state
    app.set_page("campaigns")
    settle(loop, app)
    assert s.cp_file == "re_sweep.toml" and s.cp_valid and s.cp_total == 5
    saved = (project / "re_sweep.toml").read_text()
    page.select("axis:0")
    page.set_key("values", "[]")
    settle(loop, app)
    assert (project / "re_sweep.toml").read_text() == saved
    command, name, *args = mallard.campaigns.calls[-1]
    assert (command, args) == ("plan", ["--dry-run"]) and name.startswith(".re_sweep.gui-check-")
    assert not list(project.glob(".re_sweep.gui-check-*"))
    assert not s.cp_valid and s.cp_problem["section"] == "axis:0"
    assert next(r for r in s.cp_rows if r["key"] == "values")["error"] == "is empty"
    assert next(t for t in s.cp_tree if t["id"] == "axis:0")["bad"]


def test_run_follows_the_driver_to_the_end_then_reduces_the_results(
    project: Path, loop: asyncio.AbstractEventLoop
) -> None:
    mallard = FakeMallard()
    app = make_app(project, mallard)
    page, s = app.campaign_page, app.state
    app.set_page("campaigns")
    settle(loop, app)
    page.plan()
    settle(loop, app)
    assert s.cp_points[0]["values"] == ["60"]
    page.run()
    assert s.cp_driver and mallard.campaigns.calls[-1][0] == "run"
    driver = page.driver
    assert driver is not None
    loop.run_until_complete(asyncio.to_thread(driver.proc.wait))
    page._poll_once()
    settle(loop, app)
    assert not s.cp_driver and "finished Re-160" in s.cp_driver_log
    assert s.cp_counts["done"] == 5 and s.cp_done_pct == 100
    assert [c for c in mallard.campaigns.calls if c[0] == "results"]
    assert s.cp_res_y == "Cd" and s.cp_res_x == "Re" and "<polyline" in s.cp_res_plot
    assert any(t["title"] == "Campaign finished" for t in s.h_toasts)


def test_stop_stops_the_driver_and_each_running_point_through_its_control_socket(
    project: Path, loop: asyncio.AbstractEventLoop
) -> None:
    mallard = FakeMallard()
    mallard.campaigns.driver_seconds = 30
    app = make_app(project, mallard)
    page, s = app.campaign_page, app.state
    app.set_page("campaigns")
    settle(loop, app)
    page.run()
    page._refresh_status()
    settle(loop, app)
    assert s.cp_counts["running"] == 2
    page.stop()
    settle(loop, app)
    assert page.driver is not None and not page.driver.running
    assert sorted(mallard.campaigns.ctl) == ["Re-60", "Re-80"]


def test_a_mallard_without_the_campaign_catalog_says_so(project: Path, loop: asyncio.AbstractEventLoop) -> None:
    mallard = FakeMallard()
    mallard.campaigns.keys = None
    app = make_app(project, mallard)
    app.set_page("campaigns")
    settle(loop, app)
    assert "update Mallard" in app.state.cp_unsupported and app.state.cp_file == ""
    assert mallard.campaigns.calls == []


@pytest.mark.mallard
def test_a_real_mallards_campaign_json_is_read(project: Path, real_mallard: Mallard) -> None:
    """The catalog makes the form, the dry run gives every point's values and t_stop, an error is placed at its
    key, and the driver's events end in its final status."""
    keys = real_mallard.campaign_keys()
    if keys is None:
        pytest.skip("this mallard has no campaign key catalog")
    doc = CampaignDoc(project / "re_sweep.toml", Catalog.from_json(keys))
    assert {r["key"] for r in doc.rows("axis:0")} >= {"name", "kind", "values", "set"}
    plan, _ = real_mallard.campaign("plan", doc.path, ["--dry-run"])
    assert plan is not None and plan["dry_run"] and not (project / "re_sweep").exists()
    rows = point_rows(None, plan, ["Re"])
    assert rows[-1]["values"] == ["160"] and plan["points"][0]["t_stop"] == 200.0 and rows[0]["t_stop"]
    doc.set("axis:0", "values", "[]")
    doc.save()
    _, error = real_mallard.campaign("plan", doc.path, ["--dry-run"])
    (problem,) = problems(error)
    assert (problem.section, problem.key) == ("axis:0", "values") and problem.line == 13
    doc.set("axis:0", "values", "[60]")
    doc.set_pairs("axis:0", "set", [("physics.mu", '"0.2 / Re"'), ("run.t_stop", "0.05")])
    doc.save()
    driver = real_mallard.campaign_driver(doc.path)
    driver.proc.wait(timeout=600)
    assert driver.result() is not None and driver.result()["points"][0]["status"] == "done"
    assert driver.log()[0] == "started  Re-60 (attempt 1)" and driver.log()[-1] == "finished Re-60"

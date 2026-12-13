"""Campaigns: the campaign file edited as a document, Mallard's errors placed at their keys, and the points,
results and refinement studies of `mallard campaign` (answers captured from a real build in
tests/fixtures/campaign/)."""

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
    convergence_rows,
    convergence_series,
    find_campaigns,
    parse_problem,
    point_rows,
    results_series,
    section_of,
)
from mallard_gui.plots import Curve, line_plot
from mallard_gui.session import Session
from mallard_gui.ui.app import App

from .conftest import CAMPAIGNS, FakeMallard, campaign_fixture

_names = itertools.count()


@pytest.fixture
def project(cylinder_project: Path) -> Path:
    shutil.copy(CAMPAIGNS / "re_sweep.toml", cylinder_project / "re_sweep.toml")
    return cylinder_project


# The document


def test_edits_keep_the_files_comments_and_write_tables_inline(project: Path) -> None:
    """The file is the user's: a form edit must not drop its comments or turn `set = {...}` into a [axis.set]
    table that the guide never writes."""
    doc = CampaignDoc(project / "re_sweep.toml")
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
    doc = CampaignDoc(project / "re_sweep.toml")
    doc.set_mode("axis:0", "range")
    axis = doc.data["axis"][0]
    assert (axis["range"], axis["n"], "values" in axis) == ([60, 160], 5, False)
    doc.set_mode("axis:0", "values")
    assert doc.data["axis"][0]["values"] == [60, 160] and "n" not in doc.data["axis"][0]
    doc.set("design", "type", "sobol")
    doc.set("design", "n", "8")
    doc.set_mode("axis:0", "range")
    assert "n" not in doc.data["axis"][0]


def test_keys_another_launcher_reads_are_flagged_with_mallards_reason(project: Path) -> None:
    """Mallard refuses threads, ranks, mpirun and args with a scheduler, and script with the local launcher."""
    doc = CampaignDoc(project / "re_sweep.toml")
    local = {r["key"]: r["off"] for r in doc.rows("run")}
    assert local["threads"] == "" and local["script"].startswith("for the slurm, pbs and kubernetes")
    doc.set("run", "launcher", "slurm")
    slurm = {r["key"]: r["off"] for r in doc.rows("run")}
    assert all(slurm[k].startswith("for the local launcher") for k in ("threads", "ranks", "mpirun", "args"))
    assert slurm["script"] == "" and slurm["container_root"] == "for the kubernetes launcher"


def test_only_campaign_files_are_listed(project: Path) -> None:
    (project / "notes.toml").write_text('title = "not a campaign"\n')
    (project / ".re_sweep.gui-check-0.toml").write_text((project / "re_sweep.toml").read_text())
    assert [p.name for p in find_campaigns(project)] == ["re_sweep.toml"]


# Mallard's errors, as a real build prints them


@pytest.mark.parametrize(
    ("message", "section", "key"),
    [
        ("axis[0].range: must be [low, high], two numbers", "axis:0", "range"),
        ("run.launcher: 'lsf' is not one of local, slurm, pbs, kubernetes", "run", "launcher"),
        ("unknown key axis[0].foo", "axis:0", "foo"),
        ("qoi[1].value is required", "qoi:1", "value"),
        ("design.n: a sobol design needs the number of samples, n >= 1", "design", "n"),
        ("run: concurrency, ranks and threads must be at least 1, retries at least 0", "run", ""),
        ("run.threads: is for the local launcher; the job script sets how a slurm job runs", "run", "threads"),
        ("axis 'Re': a range needs n in a product design", "axis:0", "n"),
        ("point Re-60: key 'mesh[0].x': 'mesh' is not an array of tables in the base input", "axis:0", "set"),
        ("no [[axis]]", "axes", ""),
    ],
)
def test_an_error_is_placed_at_the_key_it_names(message: str, section: str, key: str, tmp_path: Path) -> None:
    path = tmp_path / "c.toml"
    axes = [{"name": "Re", "set": {"mesh[0].x": 1}}]
    problem = section_of(parse_problem(f"mallard campaign status: {path}: {message}\n", path), axes)
    assert (problem.section, problem.key) == (section, key)
    assert str(path) not in problem.text


# Points, results and convergence


def test_points_take_their_values_from_point_json_and_progress_from_t_stop(tmp_path: Path) -> None:
    """Status has no axis values: a planned point's come from its point.json, and how far a running one is from
    its own input's t_stop."""
    status = campaign_fixture("re_sweep.status_mid.json", tmp_path)
    plan = campaign_fixture("re_sweep.plan.json", tmp_path)
    for p in plan["points"]:
        Path(p["directory"]).mkdir(parents=True)
        (Path(p["directory"]) / "point.json").write_text(json.dumps(p))
        (Path(p["directory"]) / "input.toml").write_text("[run]\nt_stop = 200.0\n")
    rows = point_rows(status, None, ["Re"])
    assert [r["values"] for r in rows] == [["60"], ["80"], ["100"], ["130"], ["160"]]
    running = [r for r in rows if r["status"] == "running"]
    t = status["points"][0]["t"]
    assert running[0]["progress"] == round(100 * t / 200.0, 1) and rows[-1]["progress"] == 0.0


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
    mallard.campaigns.errors["values = []"] = "axis[0].values: is empty"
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
    assert mallard.campaigns.calls[-1][1].startswith(".re_sweep.gui-check-")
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

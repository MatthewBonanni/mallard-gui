"""Inert runs of finite-rate and flamelet gases against a real build (mallard#1702): a reacting case switched to
inert through the gas model's choice writes what Mallard calls that model, passes `mallard check` and runs a step."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

import pytest

from mallard_gui.mallard import Mallard
from mallard_gui.session import Session

pytestmark = pytest.mark.mallard

BOX = """[run]
n_steps = 1
cfl = 0.5

[mesh]
type = "cartesian"
Nx = 4
Ny = 4
Lx = 2.8e-3
Ly = 2.8e-3

[[periodic]]
zones = ["left", "right"]

[[periodic]]
zones = ["bottom", "top"]

[initialize]
type = "constant"
p = 101325.0
T = {T}
u = [30.0, 10.0]
{state}

[physics]
type = "euler"
{physics}
{chemistry}
[output]
check_interval = 1000000
"""

FINITE_RATE = BOX.format(
    T=1200.0,
    state="Y = {H2 = 0.03, O2 = 0.2, N2 = 0.77}",
    physics='gas = "mixture"\nmechanism = "h2o2.yaml"\n',
    chemistry="[chemistry]\nrtol = 1e-8\n",
)
FLAMELET = BOX.format(
    T=300.0,
    state="Z = 0.3\nC = 0.05",
    physics='gas = "flamelet"\ntable = "solver_reactor.h5"\n',
    chemistry="",
)


@pytest.fixture
def source(real_mallard: Mallard) -> Path:
    root = real_mallard.data_dir() or Path(os.environ.get("MALLARD_DATA_DIR", "/nonexistent"))
    if not (root / "mechanisms" / "h2o2.yaml").is_file():
        pytest.skip("needs Mallard's source tree: a build run in place, or MALLARD_DATA_DIR naming the checkout")
    return root


def go_inert(project: Path, mallard: Mallard, reacting: str, inert: str) -> Session:
    """The case's card of the gas model choice, switched from reacting to inert as its Inert button does."""
    s = Session(project, mallard)
    s.check()
    [card] = [o for o in s.properties("section:physics")["groups"][0]["models"]["options"] if o["name"] == reacting]
    assert s.gas_models is not None and s.gas_models["current"] == reacting
    assert card["inert"]["name"] == inert
    s.set_gas_model(card["inert"]["name"])
    s.save()
    report = s.check()
    assert report.status != "error", [d.message for d in report.diagnostics]
    assert s.gas_models is not None and s.gas_models["current"] == inert  # what Mallard calls the input now
    run = mallard.run(["-i", "input.toml"], cwd=project)
    assert run.returncode == 0, run.stderr
    return s


def test_an_inert_finite_rate_case_checks_and_runs_a_step(tmp_path: Path, real_mallard: Mallard, source: Path) -> None:
    shutil.copy(source / "mechanisms" / "h2o2.yaml", tmp_path)
    (tmp_path / "input.toml").write_text(FINITE_RATE)
    s = go_inert(tmp_path, real_mallard, "finite_rate", "frozen")
    assert dict(s.doc.get("chemistry")) == {"enabled": False}  # rtol, which an inert mixture refuses, is gone
    text = (tmp_path / "input.toml").read_text()
    assert text.index("[chemistry]") < text.index("[output]")  # where the user had it


def test_an_inert_flamelet_case_checks_and_runs_a_step(tmp_path: Path, real_mallard: Mallard, source: Path) -> None:
    table = source / "test" / "data" / "flamelet" / "solver_reactor.h5"
    build = json.loads(real_mallard.run(["version", "--format", "json"], cwd=tmp_path, kokkos=False).stdout)["build"]
    if not build.get("hdf5") or not table.is_file():
        pytest.skip("needs an HDF5 build and Mallard's flamelet test tables")
    shutil.copy(table, tmp_path)
    (tmp_path / "input.toml").write_text(FLAMELET)
    s = go_inert(tmp_path, real_mallard, "flamelet", "frozen_flamelet")
    assert dict(s.doc.get("chemistry")) == {"enabled": False} and s.doc.get("physics.table") == "solver_reactor.h5"


def test_a_thickened_flame_an_inert_table_refuses_is_flagged_at_its_table(
    tmp_path: Path, real_mallard: Mallard, source: Path
) -> None:
    """`[les.combustion]` with an inert table: Mallard's error on the table itself shows under its heading."""
    table = source / "test" / "data" / "flamelet" / "solver_reactor.h5"
    if not table.is_file():
        pytest.skip("needs Mallard's flamelet test tables")
    shutil.copy(table, tmp_path)
    les = '\n[les]\nmodel = "smagorinsky"\n\n[les.combustion]\nmodel = "tfles"\ndelta_L = 4e-4\ns_L = 0.4\n'
    text = FLAMELET.replace('type = "euler"', 'type = "navier_stokes"') + les
    (tmp_path / "input.toml").write_text(text.replace("[output]", "[chemistry]\nenabled = false\n\n[output]"))
    s = Session(tmp_path, real_mallard)
    s.check()
    if s.gas_models is None or s.gas_models["current"] != "frozen_flamelet":
        pytest.skip("needs an HDF5 build of mallard#1702")
    group = next(g for g in s.properties("section:les")["groups"] if g["id"] == "les.combustion")
    assert group["severity"] == "error" and "[les.combustion]" in group["error"]

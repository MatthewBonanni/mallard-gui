"""Mallard's high-order view (docs/guide/output.md#high-order-view) in the results viewer: a TENO run's
`PREFIX_high_order` series of Lagrange cells, written by Mallard (2D: TENO order 5 on quadrilaterals and
triangles; 3D: order 3 on tetrahedra), drawn through each cell's polynomial."""

from __future__ import annotations

import shutil
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from vtkmodules.util.numpy_support import vtk_to_numpy
from vtkmodules.vtkCommonCore import reference, vtkIdList
from vtkmodules.vtkCommonDataModel import vtkStaticCellLocator

from mallard_gui.viewer import high_order
from mallard_gui.viewer.catalog import discover
from mallard_gui.viewer.engine import ResultScene

FIXTURES = Path(__file__).parent / "fixtures" / "high_order"


@pytest.fixture(params=["2d", "3d"])
def run(request: pytest.FixtureRequest, tmp_path: Path) -> Path:
    return Path(shutil.copytree(FIXTURES / request.param, tmp_path / request.param))


def shown(run: Path) -> ResultScene:
    s = ResultScene(run.parent)
    s.open(run.name)
    s.show("solut/flow_high_order", 0)
    return s


def test_the_high_order_view_is_listed_as_its_writers_with_its_fields(run: Path) -> None:
    series = {s.id: s for s in discover(run)}
    view = series["solut/flow_high_order"]
    assert view.high_order_of == "solut/flow"
    assert view.fields == series["solut/flow"].fields == ["RHO", "P", "TENO_SIGMA"]


def polynomials_at(data: Any, x: np.ndarray[Any, Any], name: str) -> list[float]:
    """The value of `name` at x in each cell that holds x: its nodes' values weighted by its basis there."""
    locator = vtkStaticCellLocator()
    locator.SetDataSet(data)
    locator.BuildLocator()
    ids = vtkIdList()
    pad = 1e-6  # the drawn points are float32
    locator.FindCellsWithinBounds([x[0] - pad, x[0] + pad, x[1] - pad, x[1] + pad, x[2] - pad, x[2] + pad], ids)
    nodal = vtk_to_numpy(data.GetPointData().GetArray(name))
    out = []
    for k in range(ids.GetNumberOfIds()):
        cell = data.GetCell(ids.GetId(k))
        closest, pcoords, weights = [0.0] * 3, [0.0] * 3, [0.0] * cell.GetNumberOfPoints()
        sub, dist2 = reference(0), reference(0.0)
        if cell.EvaluatePosition(list(x), closest, sub, pcoords, dist2, weights) >= 0 and dist2.get() < 1e-12:
            node = [cell.GetPointId(j) for j in range(cell.GetNumberOfPoints())]
            out.append(float(np.dot(weights, nodal[node])))
    return out


def test_each_cell_is_drawn_through_its_polynomial_between_its_nodes(run: Path) -> None:
    """The drawn surface has points between each cell's nodes (VTK's default draws the nodes alone), and its
    colors there are the polynomial, as a probe of the cell evaluates it, not an average."""
    s = shown(run)
    data = s.layers["field"].data
    surface = s.layers["field"].levels[0]
    nodes = {tuple(p) for p in vtk_to_numpy(data.GetPoints().GetData()).astype(np.float64).round(6)}
    drawn = vtk_to_numpy(surface.GetPoints().GetData()).astype(np.float64)
    between = [i for i, p in enumerate(drawn) if tuple(p.round(6)) not in nodes]
    assert len(between) > len(drawn) / 2
    picked = between[:: max(1, len(between) // 200)]
    colors = vtk_to_numpy(surface.GetPointData().GetArray("RHO"))
    sampled = colors[picked]
    for i in picked:  # a point on an edge lies in neighbors too, whose polynomials differ: one of them
        assert min(abs(colors[i] - v) for v in polynomials_at(data, drawn[i], "RHO")) < 1e-7, drawn[i]
    assert np.ptp(sampled) > 1e-3  # the density bump, not flat cells


def test_a_3d_view_draws_its_boundary_not_every_cells_faces(tmp_path: Path) -> None:
    """Neighbors share no nodes in the view, yet only the box's faces are drawn: each triangle lies on one."""
    run = Path(shutil.copytree(FIXTURES / "3d", tmp_path / "3d"))
    surface = shown(run).layers["field"].levels[0]
    pts = vtk_to_numpy(surface.GetPoints().GetData())
    tris = vtk_to_numpy(surface.GetPolys().GetConnectivityArray()).reshape(-1, 3)
    on_face = np.isclose(pts[tris], 0.0) | np.isclose(pts[tris], 1.0)
    assert on_face.all(axis=1).any(axis=1).all()


def test_a_3d_cut_samples_the_polynomials_not_the_cells_corners(tmp_path: Path) -> None:
    """VTK's cut of a Lagrange cell interpolates its corners alone; the slice's colors are the polynomials. The
    plane halves the cells' height, where their subdivision samples them: exact there, linear between."""
    run = Path(shutil.copytree(FIXTURES / "3d", tmp_path / "3d"))
    s = shown(run)
    s.set_section(slice=True, origin=[0.5, 0.5, 0.5], normal=[0, 0, 1])
    cut = s.layers["slice"].data
    pts = vtk_to_numpy(cut.GetPoints().GetData()).astype(np.float64)
    colors = vtk_to_numpy(cut.GetPointData().GetArray("RHO"))
    data = s.layers["field"].data
    for i in range(0, len(pts), max(1, len(pts) // 100)):
        assert min(abs(colors[i] - v) for v in polynomials_at(data, pts[i], "RHO")) < 1e-7, pts[i]


def test_the_subdivision_samples_an_edge_at_eight_points_within_the_budget() -> None:
    assert high_order.level(4, 70, 32, 2_000_000) == 2  # degree 4: 4 segments at level 1, 8 at level 2
    assert high_order.level(2, 300, 4, 2_000_000) == 3
    assert high_order.level(2, 300, 4, 300 * 4 * 4) == 2  # over the budget at 3: coarser
    assert high_order.level(8, 10, 64, 2_000_000) == 1

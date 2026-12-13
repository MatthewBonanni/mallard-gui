"""Every region and probe the GUI draws, against Mallard's own placement of it: `mallard check --view` writes
each region a case uses as its cells (with their fractions), surfaces and curves as their pieces, and each probe
as its samples. A drawing that drifts from the solver's definition of a shape turns these red."""

from __future__ import annotations

import itertools
import math
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import tomlkit
from vtkmodules.vtkCommonCore import mutable, vtkIdList, vtkPoints
from vtkmodules.vtkCommonDataModel import vtkDataSet, vtkPolyData, vtkStaticCellLocator
from vtkmodules.vtkFiltersCore import vtkTriangleFilter
from vtkmodules.vtkFiltersGeometry import vtkGeometryFilter
from vtkmodules.vtkFiltersModeling import vtkSelectEnclosedPoints

from mallard_gui.mallard import Mallard, MallardError, find_mallard
from mallard_gui.setup.geometry import Evaluate, Preview, evaluator, preview
from mallard_gui.view.scene import read_view

CELLS = {2: 64, 3: 24}
TOL = 4e-3  # of the domain's unit size: the drawings' chords and the check's pieces


def _tetra(z0: float, z1: float) -> tuple[str, str]:
    v = [(0.3, 0.3, z0), (0.7, 0.3, z0), (0.5, 0.7, z0), (0.5, 0.5, z1)]
    faces = [(0, 2, 1), (0, 1, 3), (1, 2, 3), (2, 0, 3)]
    stl = ["solid t"]
    for f in faces:
        a, b, c = (v[k] for k in f)
        u = [b[i] - a[i] for i in range(3)]
        w = [c[i] - a[i] for i in range(3)]
        n = [u[1] * w[2] - u[2] * w[1], u[2] * w[0] - u[0] * w[2], u[0] * w[1] - u[1] * w[0]]
        stl += [f"facet normal {n[0]} {n[1]} {n[2]}", "outer loop"]
        stl += [f"vertex {p[0]} {p[1]} {p[2]}" for p in (a, b, c)]
        stl += ["endloop", "endfacet"]
    stl.append("endsolid t")
    obj = [f"v {x} {y} {z}" for x, y, z in v] + [f"f {a + 1} {b + 1} {c + 1}" for a, b, c in faces]
    return "\n".join(stl) + "\n", "\n".join(obj) + "\n"


DISK2 = {"type": "disk", "center": [0.45, 0.5], "radius": 0.2}
BALL3 = {"type": "sphere", "center": [0.45, 0.5, 0.5], "radius": 0.2}

REGIONS: dict[int, dict[str, dict[str, Any]]] = {
    2: {
        "sphere": {"type": "sphere", "center": [0.5, 0.45], "radius": 0.2},
        "disk": DISK2,
        "ellipsoid": {"type": "ellipsoid", "center": [0.5, 0.5], "semi_axes": [0.3, 0.15]},
        "cylinder_z": {"type": "cylinder", "center": [0.5, 0.5], "radius": 0.2, "inner_radius": 0.08},
        "cylinder_x": {"type": "cylinder", "center": [0.5, 0.5], "radius": 0.15, "axis": [1.0, 0.5], "length": 0.5},
        "cone": {"type": "cone", "base": [0.3, 0.3], "axis": [1.0, 1.0], "length": 0.5, "base_radius": 0.15},
        "frustum": {
            "type": "frustum",
            "base": [0.5, 0.2],
            "axis": [0.0, 1.0],
            "length": 0.6,
            "base_radius": 0.25,
            "top_radius": 0.1,
        },
        "torus_z": {"type": "torus", "center": [0.5, 0.5], "major_radius": 0.25, "minor_radius": 0.08},
        "torus_x": {"type": "torus", "center": [0.5, 0.5], "major_radius": 0.25, "minor_radius": 0.1, "axis": [1, 0]},
        "half_space": {"type": "half_space", "point": [0.5, 0.4], "normal": [1.0, 2.0]},
        "circle": {"type": "circle", "center": [0.5, 0.5], "radius": 0.3},
        "ellipse": {"type": "ellipse", "center": [0.5, 0.5], "semi_axes": [0.35, 0.2]},
        "annulus": {"type": "annulus", "center": [0.5, 0.5], "radius": 0.3, "inner_radius": 0.12},
        "rectangle": {"type": "rectangle", "center": [0.5, 0.5], "size": [0.5, 0.2]},
        "rotated": {"type": "rectangle", "center": [0.5, 0.5], "size": [0.5, 0.2], "rotate": 30, "pivot": [0.4, 0.4]},
        "polygon": {"type": "polygon", "vertices": [[0.2, 0.2], [0.8, 0.3], [0.5, 0.8]]},
        "implicit": {"type": "implicit", "f": "(x - 0.5)^2 / 0.09 + (y - 0.5)^2 / 0.04 - 1"},
        "stl": {"type": "stl", "file": "tetra.stl", "units": "m"},
        "obj": {"type": "obj", "file": "tetra.obj", "units": "m"},
        "union": {"type": "union", "regions": [DISK2, {"type": "rectangle", "center": [0.6, 0.5], "size": [0.5, 0.1]}]},
        "difference": {"type": "difference", "regions": [DISK2, {"type": "disk", "center": [0.4, 0.5], "radius": 0.1}]},
        "boundary": {"type": "boundary", "of": DISK2},
    },
    3: {
        "sphere": BALL3,
        "ellipsoid": {"type": "ellipsoid", "center": [0.5, 0.5, 0.5], "semi_axes": [0.35, 0.2, 0.15]},
        "box": {"type": "box", "center": [0.5, 0.5, 0.5], "size": [0.5, 0.3, 0.2]},
        "rotated": {
            "type": "box",
            "center": [0.5, 0.5, 0.5],
            "size": [0.5, 0.3, 0.2],
            "rotate": {"axis": [1, 1, 0], "angle": 40},
        },
        "cylinder": {
            "type": "cylinder",
            "center": [0.5, 0.5, 0.5],
            "axis": [1.0, 0.5, 0.3],
            "radius": 0.15,
            "inner_radius": 0.06,
            "length": 0.6,
        },
        "cylinder_inf": {"type": "cylinder", "center": [0.5, 0.5, 0.5], "axis": [0.0, 0.0, 1.0], "radius": 0.2},
        "cone": {"type": "cone", "base": [0.3, 0.3, 0.3], "axis": [1.0, 1.0, 1.0], "length": 0.6, "base_radius": 0.2},
        "frustum": {
            "type": "frustum",
            "base": [0.5, 0.5, 0.2],
            "axis": [0.0, 0.3, 1.0],
            "length": 0.6,
            "base_radius": 0.25,
            "top_radius": 0.1,
        },
        "torus": {
            "type": "torus",
            "center": [0.5, 0.5, 0.5],
            "axis": [1.0, 0.0, 1.0],
            "major_radius": 0.25,
            "minor_radius": 0.1,
        },
        "half_space": {"type": "half_space", "point": [0.5, 0.5, 0.4], "normal": [1.0, 1.0, 2.0]},
        "circle": {"type": "circle", "center": [0.5, 0.5, 0.5], "radius": 0.3, "normal": [0.0, 1.0, 1.0]},
        "ellipse": {"type": "ellipse", "center": [0.5, 0.5, 0.5], "semi_axes": [0.35, 0.2], "normal": [1.0, 0.0, 2.0]},
        "disk": {"type": "disk", "center": [0.5, 0.5, 0.5], "radius": 0.3, "normal": [0.3, 1.0, 0.0]},
        "annulus": {
            "type": "annulus",
            "center": [0.5, 0.5, 0.5],
            "radius": 0.3,
            "inner_radius": 0.1,
            "normal": [0.0, 0.0, 1.0],
        },
        "rectangle": {
            "type": "rectangle",
            "center": [0.5, 0.5, 0.5],
            "size": [0.5, 0.2],
            "normal": [1.0, 1.0, 0.0],
            "reference": [0.0, 0.0, 1.0],
        },
        "polygon": {"type": "polygon", "vertices": [[0.2, 0.2, 0.3], [0.8, 0.3, 0.5], [0.5, 0.8, 0.7]]},
        "implicit": {"type": "implicit", "f": "(x - 0.5)^2 / 0.09 + (y - 0.5)^2 / 0.04 + (z - 0.5)^2 / 0.0225 - 1"},
        "stl": {"type": "stl", "file": "tetra.stl", "units": "m"},
        "obj": {"type": "obj", "file": "tetra.obj", "units": "m"},
        "union": {
            "type": "union",
            "regions": [BALL3, {"type": "box", "center": [0.6, 0.5, 0.5], "size": [0.5, 0.1, 0.1]}],
        },
        "intersection": {
            "type": "intersection",
            "regions": [BALL3, {"type": "half_space", "point": [0.45, 0.5, 0.5], "normal": [0, 0, 1]}],
        },
        "boundary": {"type": "boundary", "of": BALL3},
    },
}

PROBES: dict[int, list[dict[str, Any]]] = {
    2: [
        {"name": "point", "type": "point", "point": [0.31, 0.62]},
        {"name": "points", "type": "points", "points": [[0.2, 0.3], [0.7, 0.6]]},
        {"name": "line", "type": "line", "start": [0.1, 0.2], "end": [0.9, 0.7], "n_points": 7},
        {"name": "polyline", "type": "polyline", "vertices": [[0.1, 0.1], [0.5, 0.9], [0.9, 0.2]], "n_points": 5},
        {"name": "circle", "type": "circle", "center": [0.5, 0.5], "radius": 0.3, "n_points": 12},
        {"name": "arc", "type": "arc", "center": [0.5, 0.5], "radius": 0.3, "angles": [-30, 120], "n_points": 6},
        {
            "name": "curve",
            "type": "curve",
            "x": "0.5 + 0.3 * cos(s)",
            "y": "0.5 + 0.2 * sin(2 * s)",
            "s_range": [0, 3],
            "n_points": 9,
        },
        {"name": "plane", "type": "plane", "start": [0.4, 0.1], "end": [0.4, 0.9], "n_points": 5},
        {
            "name": "moved",
            "type": "line",
            "start": [0.1, 0.2],
            "end": [0.6, 0.2],
            "n_points": 4,
            "rotate": 30,
            "pivot": [0.1, 0.2],
            "translate": [0.0, 0.1],
        },
    ],
    3: [
        {"name": "point", "type": "point", "point": [0.31, 0.62, 0.4]},
        {"name": "line", "type": "line", "start": [0.1, 0.2, 0.3], "end": [0.9, 0.7, 0.6], "n_points": 7},
        {
            "name": "circle",
            "type": "circle",
            "center": [0.5, 0.5, 0.5],
            "radius": 0.3,
            "normal": [1, 1, 0],
            "n_points": 12,
        },
        {
            "name": "arc",
            "type": "arc",
            "center": [0.5, 0.5, 0.5],
            "radius": 0.3,
            "normal": [0, 1, 2],
            "angles": [10, 200],
            "n_points": 6,
        },
        {
            "name": "curve",
            "type": "curve",
            "x": "0.5 + 0.3 * cos(s)",
            "y": "0.5 + 0.3 * sin(s)",
            "z": "0.2 + 0.1 * s",
            "s_range": [0, 5],
            "n_points": 11,
        },
        {"name": "plane", "type": "plane", "start": [0.2, 0.1, 0.6], "end": [0.8, 0.9, 0.6], "n_points": [4, 5]},
        {
            "name": "surface",
            "type": "surface",
            "x": "0.5 + 0.3 * cos(u)",
            "y": "0.5 + 0.3 * sin(u)",
            "z": "v",
            "u_range": [0, 3],
            "v_range": [0.2, 0.8],
            "n_points": [6, 4],
        },
        {"name": "cut_plane", "type": "cut_plane", "point": [0.5, 0.5, 0.45], "normal": [0, 1, 1]},
    ],
}


def _header(dim: int) -> str:
    n = CELLS[dim]
    mesh = f'[mesh]\ntype = "cartesian"\nNx = {n}\nNy = {n}\nLx = 1.0\nLy = 1.0\n'
    zones = [("left", "right"), ("bottom", "top")]
    if dim == 3:
        mesh += f"Nz = {n}\nLz = 1.0\n"
        zones.append(("back", "front"))
    periodic = "".join(f'[[periodic]]\nzones = ["{a}", "{b}"]\n' for a, b in zones)
    u = "[0.0, 0.0, 0.0]" if dim == 3 else "[0.0, 0.0]"
    return (
        "[run]\nn_steps = 1\ncfl = 0.5\n"
        + mesh
        + periodic
        + f"[initialize]\np = 1.0\nT = 1.0\nu = {u}\n"
        + '[physics]\ntype = "euler"\ngamma = 1.4\np_ref = 1.0\nT_ref = 1.0\nrho_ref = 1.0\n'
    )


@pytest.fixture(scope="module")
def mallard_exe() -> Path:
    try:
        return find_mallard()
    except MallardError:
        pytest.skip("no mallard build: set MALLARD or put mallard on PATH")


def mallard_view(exe: Path, dim: int, where: Path) -> dict[str, vtkDataSet]:
    """The blocks `mallard check --view` writes for every region and probe of this module, by name."""
    where.mkdir(parents=True, exist_ok=True)
    stl, obj = _tetra(-0.5, 0.5) if dim == 2 else _tetra(0.2, 0.8)
    (where / "tetra.stl").write_text(stl)
    (where / "tetra.obj").write_text(obj)
    doc = tomlkit.parse(_header(dim))
    doc["regions"] = REGIONS[dim]
    probes = [{"name": f"in_{n}", "region": n, "fields": ["P"]} for n in REGIONS[dim]]
    doc["probes"] = probes + [{**p, "fields": ["P"]} for p in PROBES[dim]]
    (where / "input.toml").write_text(tomlkit.dumps(doc))
    out = subprocess.run(
        [str(exe), "check", "input.toml", "--view", "view", "--kokkos-num-threads=2"],
        cwd=where,
        capture_output=True,
        text=True,
        timeout=600,
    )
    files = list((where / "view").glob("case.vt*"))
    assert out.returncode == 0 and files, out.stdout[-3000:] + out.stderr[-2000:]
    return {name: ds for name, get in read_view(files[0]) if (ds := get()) is not None}


@pytest.fixture(scope="module")
def views(mallard_exe: Path, tmp_path_factory: pytest.TempPathFactory) -> dict[int, dict[str, vtkDataSet]]:
    return {dim: mallard_view(mallard_exe, dim, tmp_path_factory.mktemp(f"view{dim}")) for dim in (2, 3)}


@pytest.fixture(scope="module")
def evaluate(mallard_exe: Path) -> Evaluate:
    return evaluator(Mallard(mallard_exe, threads=2).eval_expression)


def drawn(table: Any, dim: int, evaluate: Evaluate, root: Path | None = None) -> Preview:
    bounds = (0.0, 1.0, 0.0, 1.0, 0.0, 1.0 if dim == 3 else 0.0)
    p = preview(table, dim, {}, bounds, root, evaluate)
    assert p.poly.GetNumberOfPoints() or p.samples, p.note
    return p


def _centers(ds: vtkDataSet) -> list[tuple[float, float, float]]:
    out = []
    for i in range(ds.GetNumberOfCells()):
        b = ds.GetCell(i).GetBounds()
        out.append(((b[0] + b[1]) / 2, (b[2] + b[3]) / 2, (b[4] + b[5]) / 2))
    return out


def _inside_2d(poly: vtkPolyData, pts: Sequence[tuple[float, float, float]]) -> list[bool]:
    """Even-odd over the drawing's line segments (its closed curves, holes included)."""
    segs = []
    lines = poly.GetLines()
    lines.InitTraversal()
    ids = vtkIdList()
    while lines.GetNextCell(ids):
        loop = [poly.GetPoint(ids.GetId(k)) for k in range(ids.GetNumberOfIds())]
        segs += list(itertools.pairwise(loop))
    out = []
    for x, y, _ in pts:
        c = False
        for (x0, y0, _), (x1, y1, _) in segs:
            if (y0 > y) != (y1 > y) and x < x0 + (y - y0) * (x1 - x0) / (y1 - y0):
                c = not c
        out.append(c)
    return out


def _inside_3d(poly: vtkPolyData, pts: Sequence[tuple[float, float, float]]) -> list[bool]:
    tri = vtkTriangleFilter()
    tri.SetInputData(poly)
    tri.Update()
    points = vtkPoints()
    for p in pts:
        points.InsertNextPoint(*p)
    query = vtkPolyData()
    query.SetPoints(points)
    sel = vtkSelectEnclosedPoints()
    sel.SetInputData(query)
    sel.SetSurfaceData(tri.GetOutput())
    sel.SetTolerance(1e-6)
    sel.Update()
    return [bool(sel.IsInside(i)) for i in range(len(pts))]


def _surface(ds: vtkDataSet) -> vtkPolyData:
    if isinstance(ds, vtkPolyData):
        return ds
    g = vtkGeometryFilter()
    g.SetInputData(ds)
    g.Update()
    return g.GetOutput()


def _distance(poly: vtkPolyData, pts: Sequence[tuple[float, float, float]]) -> float:
    """The largest distance from these points to the drawing's cells."""
    loc = vtkStaticCellLocator()
    loc.SetDataSet(poly)
    loc.BuildLocator()
    worst = 0.0
    closest = [0.0, 0.0, 0.0]
    cid, sid, dist2 = mutable(0), mutable(0), mutable(0.0)
    for p in pts:
        loc.FindClosestPoint(p, closest, cid, sid, dist2)
        worst = max(worst, math.sqrt(float(dist2)))
    return worst


def _points(ds: vtkDataSet) -> list[tuple[float, float, float]]:
    return [ds.GetPoint(i) for i in range(ds.GetNumberOfPoints())]


def _in_domain(p: Sequence[float], dim: int) -> bool:
    return all(-1e-9 <= p[i] <= 1 + 1e-9 for i in range(dim))


def compare_region(view: Mapping[str, vtkDataSet], name: str, p: Preview, dim: int) -> None:
    block, mesh = view[name], view["domain"]
    if p.dimension == dim:
        fraction = block.GetCellData().GetArray("FRACTION")
        full = [c for i, c in enumerate(_centers(block)) if fraction.GetValue(i) > 0.999]
        listed = {tuple(round(v, 9) for v in c) for c in _centers(block)}
        empty = [c for c in _centers(mesh) if tuple(round(v, 9) for v in c) not in listed]
        inside = _inside_2d if dim == 2 else _inside_3d
        assert full and all(inside(p.poly, full)), f"{name}: cells the region fills are outside the drawing"
        assert not any(inside(p.poly, empty)), f"{name}: cells the region misses are inside the drawing"
        return
    surface = _surface(block)
    assert surface.GetNumberOfCells(), f"{name}: no pieces"
    assert p.dimension == (1 if surface.GetNumberOfPolys() == 0 else 2), name
    assert _distance(p.poly, _points(surface)) < TOL, f"{name}: the check's pieces are off the drawing"
    mine = [q for q in _points(p.poly) if _in_domain(q, dim)]
    assert _distance(surface, mine) < TOL, f"{name}: the drawing is off the check's pieces"


@pytest.mark.parametrize(("dim", "name"), [(d, n) for d in (2, 3) for n in REGIONS[d]])
def test_each_region_is_drawn_where_mallard_places_it(
    views: dict[int, dict[str, vtkDataSet]], evaluate: Evaluate, tmp_path: Path, dim: int, name: str
) -> None:
    stl, obj = _tetra(-0.5, 0.5) if dim == 2 else _tetra(0.2, 0.8)
    (tmp_path / "tetra.stl").write_text(stl)
    (tmp_path / "tetra.obj").write_text(obj)
    compare_region(views[dim], name, drawn(REGIONS[dim][name], dim, evaluate, tmp_path), dim)


def _rounded(pts: Sequence[Sequence[float]]) -> set[tuple[float, ...]]:
    return {tuple(round(float(v), 7) + 0.0 for v in q[:3]) for q in pts}


@pytest.mark.parametrize(("dim", "index"), [(d, i) for d in (2, 3) for i in range(len(PROBES[d]))])
def test_each_probe_is_drawn_with_mallards_samples(
    views: dict[int, dict[str, vtkDataSet]], evaluate: Evaluate, dim: int, index: int
) -> None:
    table = PROBES[dim][index]
    block = views[dim][f'probes[name = "{table["name"]}"]']
    p = drawn(table, dim, evaluate)
    if table["type"] == "cut_plane":  # sampled at the cells it cuts: its points lie on the drawn plane
        assert _distance(p.poly, _points(block)) < TOL
        return
    assert _rounded(p.samples) == _rounded(_points(block))
    if p.dimension > 0:
        assert _distance(p.poly, _points(block)) < TOL

"""Surfaces of Mallard's high-order view (docs/guide/output.md#high-order-view): VTK Lagrange cells of the
reconstruction's degree, their nodes unshared between cells.

VTK draws a Lagrange cell through its nodes alone unless the surface filter subdivides it
(`NonlinearSubdivisionLevel`): level 1 is the triangles between the nodes, each level after it halves them,
evaluating the cell's polynomial at the new points. A surface here samples each cell edge at
`SAMPLES_PER_EDGE` points or more, as the triangle budget allows. In 3D the boundary is the faces no other
cell shares, matched by their corners: the unshared nodes would make every cell face a boundary.
"""

from __future__ import annotations

import math
from typing import Any, TypeGuard

import numpy as np
from vtkmodules.util.numpy_support import vtk_to_numpy
from vtkmodules.vtkCommonCore import vtkIdList
from vtkmodules.vtkCommonDataModel import (
    VTK_LAGRANGE_CURVE,
    VTK_LAGRANGE_HEXAHEDRON,
    VTK_LAGRANGE_PYRAMID,
    VTK_LAGRANGE_QUADRILATERAL,
    VTK_LAGRANGE_TETRAHEDRON,
    VTK_LAGRANGE_TRIANGLE,
    VTK_LAGRANGE_WEDGE,
    vtkGenericCell,
    vtkUnstructuredGrid,
)
from vtkmodules.vtkFiltersGeneral import vtkTessellatorFilter
from vtkmodules.vtkFiltersGeometry import vtkDataSetSurfaceFilter

SAMPLES_PER_EDGE = 8
MAX_LEVEL = 4
TETS_PER_CELL = 20  # vtkTessellatorFilter's tetrahedra per cell at one subdivision; about 5 times more per level

LAGRANGE = frozenset(
    {
        VTK_LAGRANGE_CURVE,
        VTK_LAGRANGE_TRIANGLE,
        VTK_LAGRANGE_QUADRILATERAL,
        VTK_LAGRANGE_TETRAHEDRON,
        VTK_LAGRANGE_HEXAHEDRON,
        VTK_LAGRANGE_WEDGE,
        VTK_LAGRANGE_PYRAMID,
    }
)
SOLIDS = frozenset({VTK_LAGRANGE_TETRAHEDRON, VTK_LAGRANGE_HEXAHEDRON, VTK_LAGRANGE_WEDGE, VTK_LAGRANGE_PYRAMID})
# VTK's linear faces of each solid by corner index; a Lagrange cell's first points are its corners in that order
FACES: dict[int, tuple[tuple[int, ...], ...]] = {
    VTK_LAGRANGE_TETRAHEDRON: ((0, 1, 3), (1, 2, 3), (2, 0, 3), (0, 2, 1)),
    VTK_LAGRANGE_HEXAHEDRON: ((0, 4, 7, 3), (1, 2, 6, 5), (0, 1, 5, 4), (3, 7, 6, 2), (0, 3, 2, 1), (4, 5, 6, 7)),
    VTK_LAGRANGE_WEDGE: ((0, 1, 2), (3, 5, 4), (0, 3, 4, 1), (1, 4, 5, 2), (2, 5, 3, 0)),
    VTK_LAGRANGE_PYRAMID: ((0, 3, 2, 1), (0, 1, 4), (1, 2, 4), (2, 3, 4), (3, 0, 4)),
}


def has_cells(data: Any) -> TypeGuard[vtkUnstructuredGrid]:
    """Whether a dataset holds Lagrange cells (Mallard's high-order view)."""
    if not isinstance(data, vtkUnstructuredGrid) or data.GetNumberOfCells() == 0:
        return False
    return bool(LAGRANGE & set(np.unique(vtk_to_numpy(data.GetCellTypes())).tolist()))


def degree(n_points: int, cell_type: int) -> int:
    """A Lagrange triangle's or quadrilateral's degree from its node count."""
    if cell_type == VTK_LAGRANGE_QUADRILATERAL:
        return max(1, round(math.sqrt(n_points)) - 1)
    return max(1, round((math.sqrt(8 * n_points + 1) - 3) / 2))  # (p + 1)(p + 2) / 2 nodes


def level(p: int, faces: int, triangles_per_face: int, budget: int) -> int:
    """The subdivision level that samples an edge of degree p at SAMPLES_PER_EDGE points (level L: p 2^(L-1)
    segments), lowered while `faces` faces of `triangles_per_face` triangles at level 1 exceed `budget`."""
    want = 1 + max(0, math.ceil(math.log2(SAMPLES_PER_EDGE / p)))
    lv = min(want, MAX_LEVEL)
    while lv > 1 and faces * triangles_per_face * 4 ** (lv - 1) > budget:
        lv -= 1
    return lv


def boundary(data: vtkUnstructuredGrid) -> vtkUnstructuredGrid:
    """The faces of a grid of Lagrange solids that no other cell shares, as Lagrange triangles and
    quadrilaterals on the grid's own nodes, each with its cell's cell data."""
    pts = vtk_to_numpy(data.GetPoints().GetData())
    types = vtk_to_numpy(data.GetCellTypes())
    offsets = vtk_to_numpy(data.GetCells().GetOffsetsArray())
    conn = vtk_to_numpy(data.GetCells().GetConnectivityArray())
    corner_ids: list[np.ndarray[Any, Any]] = []
    owners: list[np.ndarray[Any, Any]] = []
    for t in np.unique(types):
        cells = np.flatnonzero(types == t)
        for local in FACES.get(int(t), ()):
            ids = conn[offsets[cells][:, None] + np.array(local)]
            corner_ids.append(np.pad(ids, ((0, 0), (0, 4 - len(local))), constant_values=-1))
            owners.append(cells)
    out = vtkUnstructuredGrid()
    out.SetPoints(data.GetPoints())
    out.GetPointData().ShallowCopy(data.GetPointData())
    if not corner_ids:
        return out
    corners = np.concatenate(corner_ids)
    owner = np.concatenate(owners)
    _, merged = np.unique(pts, axis=0, return_inverse=True)  # coincident nodes of neighbors: one corner
    keys = np.where(corners >= 0, merged.reshape(-1)[np.maximum(corners, 0)], -1)
    keys.sort(axis=1)
    _, inverse, counts = np.unique(keys, axis=0, return_inverse=True, return_counts=True)
    lone = counts[inverse.reshape(-1)] == 1
    out.GetCellData().CopyAllocate(data.GetCellData(), int(lone.sum()))
    cell = vtkGenericCell()
    for c, want in zip(owner[lone], corners[lone], strict=True):
        data.GetCell(int(c), cell)
        want_set = {int(i) for i in want if i >= 0}
        for f in range(cell.GetNumberOfFaces()):  # VTK's own face, found by its corners
            face = cell.GetFace(f)
            ids = face.GetPointIds()
            if {ids.GetId(k) for k in range(len(want_set))} == want_set:
                copy = vtkIdList()
                copy.DeepCopy(ids)
                n = out.InsertNextCell(face.GetCellType(), copy)
                out.GetCellData().CopyData(data.GetCellData(), int(c), n)
                break
    return out


def surface(data: vtkUnstructuredGrid, budget: int) -> vtkDataSetSurfaceFilter:
    """The surface filter drawing a high-order view: its boundary faces (in 3D) subdivided to sample each cell's
    polynomial along its edges, within `budget` triangles."""
    faces = boundary(data) if SOLIDS & set(vtk_to_numpy(data.GetCellTypes()).tolist()) else data
    filt = vtkDataSetSurfaceFilter()
    filt.SetInputData(faces)
    n = faces.GetNumberOfCells()
    if n:
        first = faces.GetCell(0)
        t = first.GetCellType()
        p = degree(first.GetNumberOfPoints(), t)
        per_face = p * p * (2 if t == VTK_LAGRANGE_QUADRILATERAL else 1)
        filt.SetNonlinearSubdivisionLevel(level(p, n, per_face, budget))
    return filt


def volume(data: vtkUnstructuredGrid, budget: int) -> vtkUnstructuredGrid:
    """A grid of Lagrange solids as linear tetrahedra whose nodes sample each cell's polynomial, for cuts through
    it: about SAMPLES_PER_EDGE points per cell edge, fewer while that would exceed `budget` cells."""
    first = data.GetCell(0)
    face = first.GetFace(0)
    p = degree(face.GetNumberOfPoints(), face.GetCellType())
    n = level(p, 1, 1, 1 << 62) - 1
    while n > 0 and data.GetNumberOfCells() * TETS_PER_CELL * 5 ** (n - 1) > budget:
        n -= 1
    if n == 0:
        return data
    tess = vtkTessellatorFilter()
    tess.SetInputData(data)
    tess.SetMaximumNumberOfSubdivisions(n)
    tess.SetChordError(0.0)
    tess.MergePointsOff()  # neighbors' polynomials differ on their shared faces
    tess.Update()
    out = vtkUnstructuredGrid()
    out.ShallowCopy(tess.GetOutput())
    return out

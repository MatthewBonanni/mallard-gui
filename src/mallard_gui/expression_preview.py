"""The expression builder's preview: which variables an expression uses, what kind of plot that makes, and the
plot. Every value comes from `mallard expression eval` (the solver's own evaluator); this only lays out its grids
and draws what it returns.

Which variables are used is found from Mallard's values too: the expression is evaluated on a small grid over
every variable it may read, and a variable is used when the values change along it.
"""

from __future__ import annotations

import io
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

import numpy as np

from .plots import axis_label, fmt, mpl_label, mpl_title

if TYPE_CHECKING:
    from matplotlib.figure import Figure

    from .figstyle import Palette

SPATIAL = ("x", "y", "z")
PROBE_AT = (0.1371, 0.8933)  # fractions of a range: probe points off any symmetry of the range
LINE_POINTS = 201
MAP_POINTS = 64
SLIDER_STEPS = 50

Grid = list[tuple[str, float, float, int]]


@dataclass
class Preview:
    """What the preview shows: `kind` "number", "line" or "map"; the axes and the fixed values of the others."""

    kind: str
    used: list[str]
    axes: list[str] = field(default_factory=list)
    fixed: dict[str, float] = field(default_factory=dict)  # the sliders' variables at their values

    @property
    def sliders(self) -> list[str]:
        return [v for v in self.used if v not in self.axes]


def probe_grid(variables: Sequence[str], ranges: Mapping[str, Sequence[float]]) -> Grid:
    """Points over every variable: three where few variables keep the grid small, else two."""
    n = 3 if len(variables) <= 7 else 2
    grid: Grid = []
    for v in variables:
        lo, hi = ranges[v]
        a, b = lo + PROBE_AT[0] * (hi - lo), lo + PROBE_AT[1] * (hi - lo)
        grid.append((v, a, b, n) if a != b else (v, a, a, 1))
    return grid


def used_variables(reply: Mapping[str, Any]) -> list[str]:
    """The variables along which the reply's values change (a value that is not finite counts as a change)."""
    names = list(reply.get("grid") or {})
    shape = [int(n) for n in reply.get("shape") or []]
    values = reply.get("values")
    if values is None or not names:
        return []
    a = np.array([np.nan if v is None else float(v) for v in values], dtype=float).reshape(shape)
    out = []
    for axis, name in enumerate(names):
        if shape[axis] < 2:
            continue
        first = np.take(a, [0], axis=axis)
        same = (a == first) | (np.isnan(a) & np.isnan(first))
        if not bool(same.all()):
            out.append(name)
    return out


def default_axes(used: Sequence[str], keep: Sequence[str] = ()) -> list[str]:
    """Up to two axes among the used variables: the user's choice while it still applies, else spatial ones
    first, so that `t` and the rest become sliders."""
    want = 1 if len(used) == 1 else min(2, len(used))
    axes = [v for v in keep if v in used][:want]
    for v in sorted(used, key=lambda v: (v not in SPATIAL, SPATIAL.index(v) if v in SPATIAL else 0)):
        if len(axes) >= want:
            break
        if v not in axes:
            axes.append(v)
    return axes


def plan(
    used: Sequence[str], keep_axes: Sequence[str], fixed: Mapping[str, float], ranges: Mapping[str, Any]
) -> Preview:
    """The preview for the variables used: none a number, one a line, two a color map, more a color map over two
    of them with sliders for the others (each at its last value, else where `start` puts it)."""
    used = list(used)
    if not used:
        return Preview("number", used)
    axes = default_axes(used, keep_axes)
    sliders = {v: float(fixed.get(v, start(v, ranges[v]))) for v in used if v not in axes}
    return Preview("line" if len(axes) == 1 else "map", used, axes, sliders)


def start(name: str, span: Sequence[float]) -> float:
    """Where a slider starts: time at its start, anything else at the middle of its range."""
    return float(span[0]) if name == "t" else (float(span[0]) + float(span[1])) / 2


def plot_grid(preview: Preview, ranges: Mapping[str, Sequence[float]]) -> Grid:
    n = LINE_POINTS if preview.kind == "line" else MAP_POINTS
    grid: Grid = [(v, float(ranges[v][0]), float(ranges[v][1]), n) for v in preview.axes]
    grid += [(v, value, value, 1) for v, value in preview.fixed.items()]
    return grid


@dataclass
class Plot:
    """Values on the axes' grid, with labels, ready to draw."""

    axes: list[str]
    coords: list[list[float]]
    values: Any  # numpy array: (n,) for a line, (nx, ny) for a map
    xlabel: str
    ylabel: str
    value_label: str
    title: str = ""


def plot_of(
    reply: Mapping[str, Any], preview: Preview, units: Mapping[str, str], value_label: str, title: str = ""
) -> Plot:
    grid = reply.get("grid") or {}
    coords = [[float(c) for c in grid[a]] for a in preview.axes]
    vals = np.array([np.nan if v is None else float(v) for v in reply["values"]], dtype=float)
    shape = [len(c) for c in coords]
    labels = [axis_label(a, units.get(a, "")) for a in preview.axes]
    return Plot(
        list(preview.axes),
        coords,
        vals.reshape(shape),
        labels[0],
        labels[1] if len(labels) > 1 else value_label,
        value_label,
        title,
    )


def draw(plot: Plot, P: Palette, fig: Figure) -> None:
    """A line plot, or a color map with contours and a colorbar, in the docs' figure style."""
    from matplotlib.colors import ListedColormap

    from .viewer.colormaps import DEFAULT, table

    ax = fig.add_subplot()
    if len(plot.axes) == 1:
        ax.plot(plot.coords[0], plot.values, color=P["teal"])
        ax.grid(True, color=P["faint"], linewidth=0.8)
        ax.set_axisbelow(True)
    else:
        X, Y = np.meshgrid(plot.coords[0], plot.coords[1], indexing="ij")
        z = np.ma.masked_invalid(plot.values)
        cmap = ListedColormap(table(DEFAULT))
        finite = z.compressed()
        if finite.size and float(finite.min()) < float(finite.max()):
            filled = ax.contourf(X, Y, z, levels=24, cmap=cmap)
            filled.set_rasterized(True)
            ax.contour(X, Y, z, levels=8, colors=P["fg"], linewidths=0.6, alpha=0.55)
            bar = fig.colorbar(filled, ax=ax)
        else:
            mesh = ax.pcolormesh(X, Y, z, cmap=cmap, shading="auto", rasterized=True)
            bar = fig.colorbar(mesh, ax=ax)
        bar.set_label(mpl_label(plot.value_label))
        bar.outline.set_edgecolor(P["muted"])
    ax.set_xlabel(mpl_label(plot.xlabel))
    ax.set_ylabel(mpl_label(plot.ylabel))
    if plot.title:
        ax.set_title(mpl_title(plot.title))


def svg(plot: Plot, P: Palette, size: tuple[int, int] = (520, 380)) -> str:
    """The plot as an inline SVG for the page, in the theme shown."""
    import matplotlib.pyplot as plt

    from .figstyle import rc

    with plt.rc_context(rc(P)):  # type: ignore[arg-type]
        fig = plt.figure(figsize=(size[0] / 96, size[1] / 96), dpi=96, layout="constrained")
        try:
            draw(plot, P, fig)
            out = io.StringIO()
            fig.savefig(out, format="svg", metadata={"Date": None})
        finally:
            plt.close(fig)
    text = out.getvalue()
    return text[text.index("<svg") :]


def number_text(value: float | None) -> str:
    if value is None or not math.isfinite(value):
        return "not a finite number"
    return fmt(value)

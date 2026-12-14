from __future__ import annotations

import itertools
import re
import xml.etree.ElementTree as ET

from mallard_gui.plots import (
    MAX_POINTS,
    Curve,
    _decimate,
    axis_label,
    fmt,
    legend_entry_width,
    line_plot,
    mpl_label,
    mpl_title,
    nice_ticks,
    tick_labels,
)


def test_tick_labels_keep_neighbours_apart() -> None:
    assert tick_labels([0, 0.25, 0.5]) == ["0", "0.25", "0.5"]
    assert tick_labels(nice_ticks(1.0015, 1.0025)) == ["1.0015", "1.00175", "1.002", "1.00225", "1.0025"]


def test_nice_ticks_cover_range_with_round_steps() -> None:
    assert nice_ticks(0, 1) == [0, 0.25, 0.5, 0.75, 1.0]
    ticks = nice_ticks(-3.7, 12.2)
    assert ticks[0] >= -3.7 and ticks[-1] <= 12.2
    steps = {round(b - a, 9) for a, b in itertools.pairwise(ticks)}
    assert steps == {5.0}
    assert len(nice_ticks(2.0, 2.0)) >= 2
    assert nice_ticks(0, float("inf")) == []


def test_fmt() -> None:
    assert fmt(0) == "0"
    assert fmt(0.25) == "0.25"
    assert fmt(1.5e-6) == "1.50e-6"
    assert fmt(2.5e6) == "2.50e6"


def test_axis_label_says_nd_only_when_told() -> None:
    assert axis_label("dt", "s") == "dt (s)"
    assert axis_label("cfl", "nd") == "cfl (nd)"
    assert axis_label("x", "") == "x"  # a unit not known is not "nd"


def test_labels_set_literals_in_mono_and_exponents_as_superscripts() -> None:
    svg = line_plot([Curve("a", [0, 1], [0, 1])], "x (m)", "rho (kg/m^3)")
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    ylabel = [t for t in root.iter(f"{ns}text") if t.get("class") == "m-axis"][1]
    assert "".join(ylabel.itertext()) == "rho (kg/m3)"
    spans = {s.text: s for s in ylabel.iter(f"{ns}tspan")}
    assert spans["rho"].get("class") == "m-lit" and spans["3"].get("baseline-shift") == "super"
    assert mpl_label("rho (kg/(m^2 s^-1))") == r"$\mathtt{rho}$ (kg/(m$^{2}$ s$^{-1}$))"
    assert mpl_label("drag coefficient (nd)") == "drag coefficient (nd)"
    assert mpl_title("initialize.u[0] at t = 0") == r"$\mathtt{initialize.\hspace{-0.2}u[0]}$ at t = 0"


def test_line_plot_has_labeled_axes_and_legend() -> None:
    svg = line_plot([Curve("a", [0, 1, 2], [1, 2, 3]), Curve("b", [0, 1, 2], [3, 2, 1])], "t (s)", "p (Pa)")
    root = ET.fromstring(svg)
    texts = ["".join(t.itertext()) for t in root.iter("{http://www.w3.org/2000/svg}text")]
    assert "t (s)" in texts and "p (Pa)" in texts
    assert "a" in texts and "b" in texts
    assert len(re.findall(r"<polyline", svg)) == 2


def test_line_plot_decimates_long_series() -> None:
    n = 100_000
    svg = line_plot([Curve("x", list(range(n)), [float(i % 7) for i in range(n)])], "step", "v")
    points = re.search(r'<polyline[^>]* points="([^"]*)"', svg)
    assert points is not None
    assert len(points.group(1).split()) <= MAX_POINTS


def test_decimation_keeps_peaks() -> None:
    n = 50_000
    y = [0.0] * n
    y[12_345] = 9.0
    y[40_000] = -4.0
    xs, ys = _decimate(list(range(n)), y)
    assert len(xs) <= MAX_POINTS
    assert (max(ys), min(ys)) == (9.0, -4.0)
    assert xs == sorted(xs)


def test_legend_wraps_inside_the_plot_instead_of_clipping() -> None:
    labels = ["Fx (N)", "Fy (N)", "Fz (N)", "Mx (N m)", "My (N m)", "Mz (N m)", "drag coefficient (nd)"]
    svg = line_plot([Curve(n, [0, 1], [0, 1]) for n in labels], "t (s)", "value", width=360)
    root = ET.fromstring(svg)
    ns = "{http://www.w3.org/2000/svg}"
    entries = [t for t in root.iter(f"{ns}text") if t.get("class") == "m-legend"]
    assert [t.text for t in entries] == labels
    for t in entries:
        assert float(t.get("x", 0)) - 15 + legend_entry_width(t.text or "") <= 360 - 10
    rows = {float(t.get("y", 0)) for t in entries}
    assert len(rows) > 1
    frame = next(r for r in root.iter(f"{ns}rect") if r.get("class") == "m-frame")
    assert float(frame.get("y", 0)) > max(rows)


def test_marked_curves_are_points_not_lines() -> None:
    from mallard_gui.plots import Curve, line_plot

    svg = line_plot(
        [Curve("run", [0, 1], [0, 1]), Curve("ref", [0, 0.5, 1], [0, 0.4, 1])], "t", "y", markers=[False, True]
    )
    assert svg.count("<polyline") == 1 and svg.count("<circle") == 3


def test_log_axes_tick_decades_and_mark_the_peak() -> None:
    f = [10 ** (k / 10) for k in range(-10, 21)]
    svg = line_plot([Curve("P", f, [1 / v for v in f])], "f (Hz)", "PSD", logx=True, logy=True, mark_x=1.0)
    assert ">0.1<" in svg and ">100<" in svg and 'class="m-mark"' in svg
    assert line_plot([Curve("P", [0, -1], [0, 1])], "f", "PSD", logx=True).count("no data yet") == 1

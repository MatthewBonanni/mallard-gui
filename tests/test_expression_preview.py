"""The builder's preview: the variables an expression uses, read from Mallard's values on a probe grid, and the
plot they make."""

from __future__ import annotations

import pytest

from mallard_gui import expression_preview as xp
from mallard_gui.mallard import Mallard

from .conftest import FakeMallard

VARIABLES = ["x", "y", "z", "t", "u"]
RANGES = {"x": [-1.0, 1.0], "y": [0.0, 2.0], "z": [0.0, 0.0], "t": [0.0, 10.0], "u": [0.0, 1.0]}


def used(mallard: FakeMallard | Mallard, text: str, key: str = 'boundaries[name = "in"].T') -> list[str]:
    return xp.used_variables(mallard.eval_expression(key, text, xp.probe_grid(VARIABLES, RANGES)))


def test_a_variable_counts_as_used_only_where_the_values_change_along_it() -> None:
    fake = FakeMallard()
    assert used(fake, "300") == []
    assert used(fake, "300 + 0 * y + x") == ["x"]
    assert used(fake, "300 + x * (1 - x) + y * (2 - y)") == ["x", "y"]  # symmetric about each range's middle
    assert used(fake, "300 + 1 / x + t") == ["x", "t"]
    assert used(fake, "300 + z") == []  # a range of one point (z in 2D) is no axis


def test_axes_are_spatial_first_and_keep_the_users_choice_while_it_applies() -> None:
    assert xp.plan(["t", "x"], [], {}, RANGES).axes == ["x", "t"]
    p = xp.plan(["x", "y", "t", "u"], [], {}, RANGES)
    assert (p.kind, p.axes, p.fixed) == ("map", ["x", "y"], {"t": 0.0, "u": 0.5})
    p = xp.plan(["x", "y", "t"], ["x", "t"], {"y": 1.5}, RANGES)
    assert (p.axes, p.fixed) == (["x", "t"], {"y": 1.5})
    assert xp.plan(["y", "t"], ["x", "t"], {}, RANGES).axes == ["t", "y"]
    assert xp.plan(["t"], ["x", "y"], {}, RANGES).kind == "line"


@pytest.mark.mallard
def test_mallards_evaluator_finds_the_variables_used_and_fills_the_preview_grid(real_mallard: Mallard) -> None:
    assert used(real_mallard, "300 + 10 * x * sin(t)") == ["x", "t"]
    assert used(real_mallard, "300 + 1q") == []  # no values: the probe's error is shown instead
    preview = xp.plan(["x", "t"], [], {}, RANGES)
    reply = real_mallard.eval_expression('boundaries[name = "in"].T', "300 + x * t", xp.plot_grid(preview, RANGES))
    plot = xp.plot_of(reply, preview, {"x": "m", "t": "s"}, "T (K)")
    assert plot.values.shape == (xp.MAP_POINTS, xp.MAP_POINTS)
    assert plot.values[-1, -1] == pytest.approx(310.0) and plot.xlabel == "x (m)"

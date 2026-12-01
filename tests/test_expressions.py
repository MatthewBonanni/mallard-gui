"""Keys that take expressions, as Mallard's key catalog marks them: each row says so and of which variables, and an
expression being typed is checked by Mallard before it is entered."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mallard_gui.mallard import Mallard
from mallard_gui.session import Session, catalog_path, region_form

from .conftest import FakeMallard, fixture_json

UNKNOWN_Q = "Failed to parse expression for initialize.rho (\"1 + q\"): unknown symbol 'q' (variables: x, y, z)"
CATALOG = fixture_json("general_keys.json")["keys"]  # captured from Mallard: its `expression` marks
MARKED = {k for k, e in CATALOG.items() if "expression" in e}


def expression_mallard() -> FakeMallard:
    fake = FakeMallard()
    fake.expression_errors = {'"1 + q"': UNKNOWN_Q}
    return fake


def session(project: Path, mallard: Any) -> Session:
    s = Session(project, mallard)
    s.refresh_catalog()
    s.check()
    return s


def all_rows(s: Session) -> list[dict[str, Any]]:
    return [r for n in s.tree() for g in s.properties(n["id"])["groups"] for r in g["rows"] if r["label"] and r["path"]]


def test_every_key_the_catalog_marks_as_an_expression_says_of_which_variables(cylinder_project: Path) -> None:
    s = session(cylinder_project, expression_mallard())
    rows = all_rows(s)

    def key(r: dict[str, Any]) -> str:  # an inline region's keys as `[regions]` names them: one parser reads both
        return region_form(catalog_path(r["path"]), MARKED)

    marked = [r for r in rows if key(r) in MARKED]
    assert {r["widget"] for r in marked} >= {"text", "vector"}
    for r in marked:
        entry = CATALOG[key(r)]
        variables = entry.get("expression_by_dim", {}).get("2", entry["expression"]["variables"])  # a 2D case
        assert r["expression"]["variables"] == variables, r["path"]
        assert r["help"]["expression"] == r["expression"]["of"]
    u = next(r for r in marked if r["path"] == 'boundaries[name = "farfield"].u')
    assert "theta" in CATALOG["boundaries.u"]["expression"]["variables"] and "theta" not in u["expression"]["variables"]
    assert [r["path"] for r in rows if r["expression"] and key(r) not in MARKED] == []
    assert any(r["path"] == "write_data[2].region.center" for r in marked)


def test_an_expression_being_typed_is_checked_by_mallard_without_writing_it(cylinder_project: Path) -> None:
    s = session(cylinder_project, expression_mallard())
    before = s.doc.text
    assert s.expression_error("initialize.rho", "1 + q") == f"E-SETUP: {UNKNOWN_Q}"
    assert s.expression_error("initialize.rho", "1 + x") == ""
    assert s.expression_error("initialize.u", ["1 + q", "0"]) == ""  # Mallard's error names another key
    assert s.doc.text == before and not s.doc.dirty


@pytest.mark.mallard
def test_mallards_catalog_marks_the_keys_that_take_expressions(real_mallard: Mallard) -> None:
    catalog, _ = real_mallard.list_keys()
    assert catalog is not None
    marked = {k: v.expression for k, v in catalog.items() if v.expression is not None}
    assert marked, (
        "Mallard's key catalog (`mallard list keys --format json`) marks no key as taking an expression: each such "
        'entry needs `"expression": {"variables": [...]}` (the variables compile_expression is given)'
    )
    assert set(marked["initialize.rho"]) == {"x", "y", "z"}


@pytest.mark.mallard
def test_mallards_parser_checks_an_expression_being_typed(real_mallard: Mallard, cylinder_project: Path) -> None:
    s = Session(cylinder_project, real_mallard)
    s.refresh_catalog()
    error = s.expression_error("initialize.rho", "1.0 + q")
    assert "initialize.rho" in error and "'q'" in error
    assert s.expression_error("initialize.rho", "1.0 + 0.1 * x") == ""


@pytest.mark.parametrize("units", ["nondimensional", "si"])
def test_a_number_key_that_takes_expressions_keeps_one_through_its_field(cylinder_project: Path, units: str) -> None:
    """#27: a number key holding an expression showed a plain field that refused any edit ("is not a valid
    number"), so writing back what it shows lost the expression."""
    path = cylinder_project / "input.toml"
    if units == "si":
        path.write_text(path.read_text().replace('units = "nondimensional"\n', ""))
    s = session(cylinder_project, expression_mallard())

    def row() -> dict[str, Any]:
        return next(r for r in all_rows(s) if r["path"] == "initialize.p")

    s.set_value("initialize.p", "1e5 + 10 * x", row()["unit_choice"])
    r = row()
    assert (r["widget"], r["number"]) == ("quantity", "1e5 + 10 * x")
    assert (r["unit_choice"], r["unit_options"]) == (("Pa", []) if units == "si" else ("", []))  # in SI, no selector
    s.set_value("initialize.p", r["number"], r["unit_choice"])
    s.set_value("initialize.p", "2e5 - y", r["unit_choice"])
    assert s.doc.get("initialize.p") == "2e5 - y"
    s.set_value('boundaries[name = "farfield"].T', "300 + t", None)  # a number field without its unit
    assert s.doc.get('boundaries[name = "farfield"].T') == "300 + t"
    with pytest.raises(ValueError, match="not a valid number"):
        s.set_value("run.cfl", "1 + x", None)  # a number key that takes no expression

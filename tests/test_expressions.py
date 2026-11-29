"""Keys that take expressions, as Mallard's key catalog marks them: each row says so and of which variables, and an
expression being typed is checked by Mallard before it is entered."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mallard_gui.mallard import Mallard
from mallard_gui.session import Session, catalog_path

from .conftest import FakeMallard, fixture_json

# Catalog entries as a build marking expressions would give them: a scalar (text field), a dimensional scalar
# (number and unit), vectors (one box per component), and a key of t only.
EXPRESSION_KEYS = {
    "initialize.rho": ["x", "y", "z"],
    "initialize.p": ["x", "y", "z"],
    "initialize.u": ["x", "y", "z"],
    "boundaries.u": ["x", "y", "z", "t"],
    "boundaries.p": ["t"],
}
UNKNOWN_Q = "Failed to parse expression for initialize.rho (\"1 + q\"): unknown symbol 'q' (variables: x, y, z)"


def expression_mallard() -> FakeMallard:
    fake = FakeMallard()
    general = fixture_json("general_keys.json")["keys"]
    fake.key_entries = {k: {**general[k], "expression": {"variables": v}} for k, v in EXPRESSION_KEYS.items()}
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
    marked = [r for r in rows if catalog_path(r["path"]) in EXPRESSION_KEYS]
    assert {catalog_path(r["path"]) for r in marked} == set(EXPRESSION_KEYS)
    assert {r["widget"] for r in marked} >= {"text", "quantity", "vector"}
    for r in marked:
        variables = EXPRESSION_KEYS[catalog_path(r["path"])]
        assert r["expression"]["variables"] == variables, r["path"]
        assert r["help"]["expression"] == r["expression"]["of"]
    assert next(r for r in marked if r["path"].endswith(".p") and "boundaries" in r["path"])["expression"]["of"] == (
        "an expression of t only"
    )
    assert [r["path"] for r in rows if r["expression"] and catalog_path(r["path"]) not in EXPRESSION_KEYS] == []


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


@pytest.mark.mallard
def test_mallards_parser_checks_an_expression_being_typed(real_mallard: Mallard, cylinder_project: Path) -> None:
    s = Session(cylinder_project, real_mallard)
    s.refresh_catalog()
    error = s.expression_error("initialize.rho", "1.0 + q")
    assert "initialize.rho" in error and "'q'" in error
    assert s.expression_error("initialize.rho", "1.0 + 0.1 * x") == ""

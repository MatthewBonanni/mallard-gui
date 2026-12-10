"""The guard that keeps every inspector control coming from one place, `Session._row` (the key's catalog entry and
value -> `Row.widget`), rendered by the one row template (`App._prop_rows`) on every page. It walks the whole
catalog: a list of output fields is always the field picker and a key naming a region or zone always a dropdown,
never free text; and no `ui/` module builds a value input of its own outside a `r.widget` branch."""

from __future__ import annotations

import ast
import re
from pathlib import Path

from mallard_gui import choices
from mallard_gui.session import Session

from .conftest import FakeMallard

UI = Path(__file__).parent.parent / "src" / "mallard_gui" / "ui"
VALUE_INPUTS = ("Input", "Select", "Textarea")
ROW = re.compile(r"(?<![\w.])r\.(value|path|set|number|vector|points|fields|checks)\b")
NOT_KEYS = {"data_page.py"}  # its rows (`r`) are files of a run, not keys


def session(project: Path) -> Session:
    s = Session(project, FakeMallard())  # type: ignore[arg-type]
    s.refresh_catalog()
    s.check()
    return s


def test_every_field_list_and_reference_in_the_catalog_gets_its_control(cylinder_project: Path) -> None:
    """Probes' fields were once free text while [[write_data]]'s had the picker."""
    s = session(cylinder_project)
    targets = s.field_targets()
    assert {"write_data", "probes", "statistics"} <= targets
    keys = sorted(set(s.general) | set(s.catalog))
    lists = [k for k in keys if k.rpartition(".")[2] == "fields" and k.rpartition(".")[0] in targets]
    references = [k for k in keys if choices.reference(k.rpartition(".")[2]) in ("regions", "zones")]
    assert {"write_data.fields", "probes.fields", "statistics.fields"} <= set(lists)
    assert {"probes.region", "probes.boundary", "forces.zone"} <= set(references)
    wrong = {k: s._row(k, None, False).widget for k in lists if s._row(k, None, False).widget != "fields"}
    wrong |= {k: w for k in references if (w := s._row(k, None, False).widget) != "select"}
    assert not wrong, wrong


def _value_inputs(tree: ast.AST) -> list[tuple[int, str]]:
    """Inputs bound to a row's value (`r.…`) that no `r.widget` condition, theirs or an enclosing block's, picks."""
    found: list[tuple[int, str]] = []

    def condition(call: ast.Call) -> str:
        return " ".join(ast.unparse(kw.value) for kw in call.keywords if kw.arg in ("v_if", "v_else_if"))

    def bound(call: ast.Call) -> bool:
        return any(ROW.search(ast.unparse(kw.value)) for kw in call.keywords if kw.arg in ("value", "checked"))

    def visit(node: ast.AST, picked: bool) -> None:
        if isinstance(node, ast.With):
            inner = picked or any(
                isinstance(i.context_expr, ast.Call) and "r.widget" in condition(i.context_expr) for i in node.items
            )
            for i in node.items:
                visit(i.context_expr, picked)
            for child in node.body:
                visit(child, inner)
            return
        call = node if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) else None
        kind = getattr(call.func, "attr", "") if call else ""
        if call and kind in VALUE_INPUTS and bound(call) and not picked and "r.widget" not in condition(call):
            found.append((call.lineno, kind))
        for sub in ast.iter_child_nodes(node):
            visit(sub, picked)

    visit(tree, False)
    return found


def test_no_ui_module_builds_a_value_input_outside_a_widget_branch() -> None:
    stray = {
        f"{path.name}:{line}": kind
        for path in sorted(UI.glob("*.py"))
        if path.name not in NOT_KEYS
        for line, kind in _value_inputs(ast.parse(path.read_text(encoding="utf-8")))
    }
    assert not stray, f"value inputs not chosen by Row.widget: {stray}"

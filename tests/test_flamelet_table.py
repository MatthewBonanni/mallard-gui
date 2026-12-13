"""A flamelet table, once the input names it: its model and axes as Mallard reads it (`mallard table check`), on
its key, its gas model card and Chemistry, with what the case's check says needs another kind of table."""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from trame.app import get_server

from mallard_gui.mallard import Diagnostic, table_summary
from mallard_gui.session import Session
from mallard_gui.ui.app import App

from .conftest import FakeMallard, fixture_json

_n = iter(range(10_000))


@pytest.fixture
def app(cylinder_project: Path) -> Iterator[App]:
    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    fake = FakeMallard()
    fake.models_fixture = "gas_models.json"
    fake.table_fixture = "table_check_fpi.json"
    a = App(Session(cylinder_project, fake), get_server(f"table-{next(_n)}", client_type="vue3"))  # type: ignore[arg-type]
    a.ctrl.view_update = lambda: None
    (cylinder_project / "fpi.h5").write_bytes(b"table")
    yield a
    for task in asyncio.all_tasks(loop):
        task.cancel()
    loop.run_until_complete(asyncio.sleep(0))
    loop.close()


FPI = "FPI table: premixed flames · axes Z, SZ, LAMBDA"


def pick_table(app: App) -> None:
    app.session.check()
    app.session.set_gas_model("flamelet", {"physics.table": "fpi.h5"})
    app.session.check()


def test_a_picked_table_shows_its_model_and_axes_wherever_it_is_chosen(app: App) -> None:
    pick_table(app)
    props = app.inspector.props("section:physics")
    row = next(r for g in props["groups"] for r in g["rows"] if r["path"] == "physics.table")
    assert row["table"] == {"summary": FPI, "refused": False, "warnings": []}
    options = [o for g in props["groups"] for o in (g.get("models") or {}).get("options", [])]
    card = next(o for o in options if o["name"] == "flamelet")
    assert card["table"]["summary"] == FPI
    chem = next(g for g in app.inspector.props("section:chemistry")["groups"] if g["id"] == "chemistry")
    assert chem["feature"]["on"] and chem["feature"]["table"]["summary"] == FPI


def test_what_needs_another_kind_of_table_is_said_beside_it(app: App) -> None:
    pick_table(app)
    needs = "les.combustion.delta_L: missing. Set delta_L and s_L, or use an fpi table."
    message = f"input.toml: line 56: {needs} See docs/input.md#les."
    app.session.report.diagnostics.append(Diagnostic("error", "E-INPUT", message, key="les.combustion.delta_L"))
    app.session.report.diagnostics.append(Diagnostic("error", "E-INPUT", "mesh: missing", key="mesh"))
    assert app.session.table_info()["warnings"] == [needs]


def test_a_table_a_run_refuses_says_why_and_each_model_says_what_it_tabulates() -> None:
    why = 'its model is "fgm", not "fpv" or "fpi"'
    refused = {**fixture_json("table_check_fpi.json"), "valid": False, "error": why}
    assert table_summary(refused) == 'refused: its model is "fgm", not "fpv" or "fpi"'
    fpv: dict[str, Any] = fixture_json("table_check_fpi.json")
    fpv["table"]["model"] = "fpv"
    assert table_summary(fpv) == "FPV table: non-premixed flamelets · axes Z, SZ, LAMBDA"


def test_a_build_without_table_check_shows_no_note(app: App) -> None:
    app.session.mallard.table_fixture = ""  # type: ignore[attr-defined]
    pick_table(app)
    assert app.session.table_info() == {}

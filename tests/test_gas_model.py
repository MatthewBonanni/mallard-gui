"""The gas model as one choice of Mallard's models (`mallard list models`): switching sets the model's keys, asks
for those it requires and removes those it does not read, in one undo step; no mapping of the GUI's own."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from mallard_gui.mallard import Mallard
from mallard_gui.session import Session

from .conftest import FakeMallard


def session(project: Path, models: bool = True) -> Session:
    fake = FakeMallard()
    fake.models_fixture = "gas_models.json" if models else ""
    s = Session(project, fake)  # type: ignore[arg-type]
    s.check()
    return s


def physics(s: Session) -> list[dict[str, Any]]:
    return list(s.properties("section:physics")["groups"])


def test_physics_leads_with_mallards_gas_models_in_place_of_the_gas_key(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    first = physics(s)[0]
    assert first["title"] == "GAS MODEL" and first["note"] == "Perfect gas"
    options = first["models"]["options"]
    assert [o["name"] for o in options] == ["perfect", "frozen", "finite_rate", "flamelet", "frozen_flamelet"]
    assert first["models"]["current"] == "perfect"
    reacting = next(o for o in options if o["name"] == "finite_rate")
    assert reacting["missing"] == ["physics.mechanism"]
    assert reacting["changes"] == ['physics.gas = "mixture"', "chemistry.enabled = true", "remove physics.units"]
    assert reacting["docs"].endswith("docs/guide/thermochemistry/#finite-rate-chemistry")
    rows = [r["path"] for g in physics(s) for r in g["rows"]]
    assert "physics.gas" not in rows


def test_switching_sets_requires_and_removes_mallards_keys_in_one_step(cylinder_project: Path) -> None:
    s = session(cylinder_project)
    with pytest.raises(ValueError, match=r"physics\.mechanism"):
        s.set_gas_model("finite_rate")
    s.set_gas_model("finite_rate", {"physics.mechanism": "h2o2.yaml"})
    assert s.doc.get("physics.gas") == "mixture" and s.doc.get("physics.mechanism") == "h2o2.yaml"
    assert s.doc.get("chemistry.enabled") is True
    s.check()
    assert physics(s)[0]["models"]["current"] == "finite_rate"
    s.set_gas_model("flamelet", {"physics.table": "fpv.h5"})
    assert s.doc.get("physics.gas") == "flamelet" and s.doc.get("physics.table") == "fpv.h5"
    assert not s.doc.has("physics.mechanism") and not s.doc.has("chemistry")
    s.doc.undo()
    assert s.doc.get("physics.gas") == "mixture" and s.doc.has("chemistry")


def test_both_inert_models_are_offered_and_write_their_keys(cylinder_project: Path) -> None:
    """A reacting mixture switched to the inert flamelet table: the option says it keeps `chemistry.enabled` (set
    to false) and drops the finite-rate keys, not the whole table, and the input then holds exactly that."""
    s = session(cylinder_project)
    s.set_gas_model("finite_rate", {"physics.mechanism": "h2o2.yaml"})
    s.doc.set("chemistry.rtol", 1e-8)
    s.doc.commit()
    s.check()
    options = {o["name"]: o for o in physics(s)[0]["models"]["options"]}
    assert options["frozen"]["title"] == "Frozen mixture"
    assert options["frozen"]["changes"] == ["chemistry.enabled = false", "remove chemistry.rtol"]
    inert = options["frozen_flamelet"]
    assert inert["title"] == "Frozen flamelet table" and inert["missing"] == ["physics.table"]
    assert inert["changes"] == [
        'physics.gas = "flamelet"',
        "chemistry.enabled = false",
        "remove physics.mechanism",
        "remove chemistry.rtol",
    ]
    s.set_gas_model("frozen_flamelet", {"physics.table": "fpv.h5"})
    assert s.doc.get("physics.gas") == "flamelet" and s.doc.get("physics.table") == "fpv.h5"
    assert dict(s.doc.get("chemistry")) == {"enabled": False} and not s.doc.has("physics.mechanism")
    s.check()
    assert physics(s)[0]["models"]["current"] == "frozen_flamelet"
    assert physics(s)[0]["note"] == "Frozen flamelet table"
    s.set_gas_model("frozen", {"physics.mechanism": "h2o2.yaml"})
    assert s.doc.get("physics.gas") == "mixture" and dict(s.doc.get("chemistry")) == {"enabled": False}


def test_each_reacting_model_carries_its_inert_twin_from_the_listing(cylinder_project: Path) -> None:
    """Twins are found from what the models set, not from their names: a listing whose models are renamed pairs the
    same way, and the perfect gas, which has no twin, stands alone."""
    s = session(cylinder_project)
    options = {o["name"]: o for o in physics(s)[0]["models"]["options"]}
    assert {n: o["chemistry"] for n, o in options.items()} == {
        "perfect": "",
        "frozen": "inert",
        "finite_rate": "reacting",
        "flamelet": "reacting",
        "frozen_flamelet": "inert",
    }
    assert options["finite_rate"]["inert"]["name"] == "frozen"
    assert options["flamelet"]["inert"]["name"] == "frozen_flamelet"
    assert "inert" not in options["perfect"]
    listing = s.gas_models or {}
    s.gas_models = {**listing, "models": [{**m, "name": m["name"][::-1]} for m in listing["models"]]}
    assert physics(s)[0]["models"]["options"][2]["inert"]["name"] == "nezorf"


def test_a_reacting_mixture_goes_inert_with_its_chemistry_off_and_back(cylinder_project: Path) -> None:
    """Inert writes `[chemistry] enabled = false` and drops the keys an inert mixture refuses, keeping the gas and
    mechanism; Reacting turns it back on; each is one step to undo."""
    s = session(cylinder_project)
    s.set_gas_model("finite_rate", {"physics.mechanism": "h2o2.yaml"})
    s.doc.set("chemistry.rtol", 1e-8)
    s.doc.commit()
    s.check()
    s.set_reacting(False)
    assert dict(s.doc.get("chemistry")) == {"enabled": False}
    assert s.doc.get("physics.gas") == "mixture" and s.doc.get("physics.mechanism") == "h2o2.yaml"
    s.check()
    assert physics(s)[0]["models"]["current"] == "frozen"
    s.set_reacting(True)
    assert dict(s.doc.get("chemistry")) == {"enabled": True}
    s.doc.undo()
    s.doc.undo()
    assert s.doc.get("chemistry.rtol") == 1e-8 and s.doc.get("chemistry.enabled") is True


def test_the_chemistry_switch_of_a_flamelet_case_is_its_reacting_or_inert_choice(cylinder_project: Path) -> None:
    """A reacting flamelet table has no `[chemistry]`: its Chemistry switch was off and asked for a mechanism.
    It is on, and turning it off and on goes inert and back without touching the table."""
    s = session(cylinder_project)
    s.set_gas_model("flamelet", {"physics.table": "fpv.h5"})
    s.check()

    def feature() -> dict[str, Any]:
        return next(g["feature"] for g in s.properties("section:chemistry")["groups"] if g["feature"])

    def tree() -> str:
        node = next(n for n in s.tree() if n["id"] == "section:chemistry")
        return f"{node['feature']} {node['value']}"

    assert feature()["on"] and not feature()["mechanism"] and tree() == "on reacting"
    s.set_feature("chemistry", False)
    assert dict(s.doc.get("chemistry")) == {"enabled": False} and s.doc.get("physics.table") == "fpv.h5"
    s.check()
    off = feature()
    assert not off["on"] and not off["mechanism"] and not off["unavailable"] and tree() == "off inert"
    assert off["blurb"].startswith("Inert (Frozen flamelet table): A flamelet table without its progress-variable")
    assert off["blurb"].endswith("Turn on runs Flamelet table (FPV).")
    s.set_feature("chemistry", True)
    assert not s.doc.has("chemistry") and s.doc.get("physics.gas") == "flamelet"


def test_a_build_without_the_listing_keeps_the_gas_key(cylinder_project: Path) -> None:
    s = session(cylinder_project, models=False)
    groups = physics(s)
    assert groups[0]["title"] != "GAS MODEL"
    assert "physics.gas" in [r["path"] for g in groups for r in g["rows"]]


class HungModels(FakeMallard):
    """`list models` run through the real command runner on a stub `mallard` that never answers it."""

    def __init__(self, stub: Path) -> None:
        super().__init__()
        self.runner = Mallard(stub, timeout=0.5)

    def gas_models(self, input_file: Path) -> dict[str, Any] | None:
        return self.runner.gas_models(input_file)


def test_a_hung_list_models_leaves_the_check_whole_and_says_so(cylinder_project: Path, tmp_path: Path) -> None:
    """A `list models` that timed out raised out of the middle of the check: its diagnostics, structure and
    boundary rows were lost. The check stands, the gas keys are shown, and a warning says why."""
    stub = tmp_path / "mallard"
    stub.write_text("#!/bin/sh\nexec sleep 30\n")
    stub.chmod(0o755)
    whole = session(cylinder_project, models=False)
    s = Session(cylinder_project, HungModels(stub))  # type: ignore[arg-type]
    report = s.check()
    assert s.structure is report and s.report is report
    *same, notice = report.diagnostics
    assert [(d.code, d.message) for d in same] == [(d.code, d.message) for d in whole.report.diagnostics]
    assert notice.severity == "warning" and notice.message.startswith("mallard list models: no answer in 0.5 s")
    assert "physics.gas" in [r["path"] for g in physics(s) for r in g["rows"]]

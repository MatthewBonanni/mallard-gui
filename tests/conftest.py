from __future__ import annotations

import copy
import json
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from mallard_gui.campaign import Driver
from mallard_gui.macos import hide_from_dock
from mallard_gui.mallard import (
    Analysis,
    Capabilities,
    CheckReport,
    Completed,
    Diagnostic,
    KeyInfo,
    Mallard,
    MallardError,
    Species,
    analysis_of,
    capabilities_from_help,
    find_mallard,
    parse_catalog,
)
from mallard_gui.session import catalog_path

FIXTURES = Path(__file__).parent / "fixtures"
H2O2_SPECIES = ("H2", "H", "O", "O2", "OH", "H2O", "HO2", "H2O2", "AR", "N2")  # list species on the h2o2 mechanism

hide_from_dock()


def fixture_json(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MALLARD_GUI_CONFIG_DIR", str(tmp_path_factory.mktemp("config")))
    monkeypatch.setenv("MALLARD_GUI_CACHE_DIR", str(tmp_path_factory.mktemp("cache")))


@pytest.fixture
def cylinder_project(tmp_path: Path) -> Path:
    shutil.copy(FIXTURES / "cylinder_input.toml", tmp_path / "input.toml")
    shutil.copy(FIXTURES / "cylinder.msh", tmp_path / "cylinder.msh")
    return tmp_path


@pytest.fixture
def real_mallard() -> Mallard:
    try:
        return Mallard(find_mallard(), threads=2)
    except MallardError:
        pytest.skip("no mallard build: set MALLARD or put mallard on PATH")


GPU_BYTES = {"a100-80": 80e9, "a100-40": 40e9, "h100-80": 80e9}


def sized(data: dict[str, Any], extra: Sequence[str]) -> dict[str, Any]:
    """`check --ranks N --memory M` as Mallard answers it for the cylinder: a part of 1536 / N owned cells with a
    halo growing with N, its peak memory by the check's own bytes per cell, sized for M."""
    args = dict(zip(extra[::2], extra[1::2], strict=False))
    if not data.get("sizing"):
        data = fixture_json("cylinder_check_cost.json")
    n = int(args.get("--ranks", 1))
    mem, sizing = data["memory"], data["sizing"]
    owned = -(-1536 // n)
    halo = 0 if n == 1 else min(1536 - owned, 40 * n)
    mem.update(target_ranks=n, target_owned=owned, target_halo=halo)
    mem["target_bytes_peak"] = sizing["fixed_bytes"] + sizing["bytes_per_cell"] * (owned + halo)
    data["cost"]["ranks"] = n
    if args.get("--memory") in GPU_BYTES:
        sizing.update(name=args["--memory"], memory=GPU_BYTES[args["--memory"]], gpu=True)
    return data


def preset_of(data: dict[str, Any]) -> str | None:
    numerics = data.get("numerics", {})
    return numerics.get("preset") or (None if "face_reconstruction" in numerics else "high_order")


class FakeMallard:
    """Answers `list keys` and `check` from captured outputs of the cylinder case."""

    def __init__(self, check: str = "cylinder_check.json", stderr: str = "", view: bool = False) -> None:
        self.executable = Path("/nonexistent/mallard")
        self.view = view  # answer with the captured case view, as `--view` would write it
        self.threads = 2
        self.check_fixture = check
        self.restart_check = ""  # the report of `check --restart`; empty: a build that classifies no key
        self.converted_check = ""  # the report of `check --restart` on a file under converted/, if other
        self.models_fixture = ""  # `list models`; empty: a build without it
        self.table_fixture = ""  # `table check`; empty: a build without it
        self.convert_fixture = ""  # `restart convert`'s summary; empty: a build without it
        self.converts: list[dict[str, str]] = []
        self.stderr = stderr
        self.checks = 0
        self.extra: list[str] = []
        self.calls: list[list[str]] = []
        self.key_entries: dict[str, dict[str, Any]] = {}  # catalog entries in place of the captured ones
        self.setups: list[str] = []  # the commands that set the case up (its mesh), in order
        self.expression_errors: dict[str, str] = {}  # text in the input -> the setup error it raises
        self.evals: list[tuple[str, str, list[str]]] = []  # expression evals: key, text, the grid's variables
        self.campaigns = FakeCampaigns()

    def campaign(
        self, command: str, path: Path, args: Sequence[str] = ()
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        return self.campaigns.campaign(command, path, args)

    def campaign_keys(self) -> dict[str, Any] | None:
        return self.campaigns.keys

    def campaign_driver(self, path: Path, args: Sequence[str] = ()) -> Driver:
        return self.campaigns.campaign_driver(path, args)

    def run(self, args: Sequence[str], cwd: Path, kokkos: bool = True, timeout: float | None = None) -> Completed:
        """Only `ctl . stop` of a campaign's point."""
        assert list(args) == ["ctl", ".", "stop"], args
        self.campaigns.ctl.append(cwd.name)
        return Completed(0, "", "", 0.0)

    def data_dir(self) -> Path | None:
        return None

    def version(self) -> str:
        return "0.10.0-test"

    def list_expressions(self) -> dict[str, Any] | None:
        data: dict[str, Any] = fixture_json("expressions.json")
        return data

    def eval_expression(self, key: str, text: str, grid: Sequence[tuple[str, float, float, int]]) -> dict[str, Any]:
        """`mallard expression eval` as a #1593 build answers it, by numpy on Python syntax (`^` a power)."""
        self.evals.append((key, text, [g[0] for g in grid]))
        entry = self._keys(None)["keys"].get(catalog_path(key), {})
        variables = list(entry.get("expression", {}).get("variables", []))
        axes = {name: np.linspace(a, b, n) if n > 1 else np.array([a]) for name, a, b, n in grid}
        mesh = np.meshgrid(*axes.values(), indexing="ij") if axes else []
        scope: dict[str, Any] = {n: getattr(np, n) for n in ("sin", "cos", "exp", "tanh", "sqrt", "pi", "abs")}
        scope.update(dict.fromkeys(variables, 0.0))
        scope.update(dict(zip(axes, mesh, strict=True)))
        reply: dict[str, Any] = {"schema": "mallard-expression-eval", "version": 1, "key": key, "expression": text}
        reply |= {"variables": variables, "grid": {k: v.tolist() for k, v in axes.items()}}
        reply |= {"shape": [len(v) for v in axes.values()], "values": None, "error": None}
        try:
            value = eval(text.replace("^", "**"), {"__builtins__": {}}, scope)
        except NameError as e:
            symbol = str(e).split("'")[1]
            message = f"\"{text}\": unknown symbol '{symbol}' (variables: {', '.join(variables)})"
            return reply | {"error": {"key": key, "message": message}}
        except SyntaxError:
            return reply | {"error": {"key": key, "message": f'"{text}": syntax error'}}
        values = np.broadcast_to(np.asarray(value, dtype=float), reply["shape"] or ()).ravel()
        return reply | {"values": [None if not np.isfinite(v) else float(v) for v in values]}

    def list_keys(self, input_file: Path | None = None) -> tuple[dict[str, KeyInfo] | None, list[Diagnostic]]:
        if input_file is not None:
            self.setups.append("list keys")
        return parse_catalog(self._keys(input_file)), []

    def _keys(self, input_file: Path | None) -> dict[str, Any]:
        data = fixture_json("cylinder_keys.json" if input_file else "general_keys.json")
        if input_file is not None and 'gas = "mixture"' in input_file.read_text():
            # A mixture case reads the compositions the captured perfect-gas case does not
            text = input_file.read_text()
            for table in ("initialize", "boundaries"):
                for basis in ("X", "Y"):
                    data["keys"][f"{table}.{basis}"] = {"set": f"{basis} = {{" in text}
        for path, entry in self.key_entries.items():
            entry = dict(entry)
            case = entry.pop("case", False)  # also a key the case reads, beyond the captured case's
            if input_file is None or path in data["keys"] or case:
                data["keys"][path] = {"set": data["keys"].get(path, {}).get("set", False), **entry}
        return data

    def check(
        self,
        input_file: Path,
        view_dir: Path | None = None,
        extra: Sequence[str] = (),
        catalog: Path | None = None,
    ) -> CheckReport:
        self.setups.append("check")
        if catalog is not None:
            catalog.write_text(json.dumps(self._keys(input_file)["keys"]), encoding="utf-8")
        self.checks += 1
        self.extra = list(extra)
        self.calls.append(self.extra)
        name = "cylinder_check_cost.json" if extra else self.check_fixture
        if "--restart" in extra:
            name = self.restart_check or self.check_fixture
            if self.converted_check and Path(extra[list(extra).index("--restart") + 1]).parent.name == "converted":
                name = self.converted_check
        data = fixture_json(name)
        for needle, error in self.expression_errors.items():
            if needle in input_file.read_text(encoding="utf-8"):
                data.setdefault("diagnostics", []).insert(0, {"severity": "error", "code": "E-SETUP", "message": error})
                data["errors"] = data.get("errors", 0) + 1
        if "--ranks" in extra or "--memory" in extra:
            data = sized(data, extra)
        report = CheckReport.from_json(data, self.stderr)
        if self.view and view_dir is not None:
            own = FIXTURES / self.check_fixture.replace("_check.json", "_view")  # box_check: box_view
            found = [own / f for f in ("case.vtm", "case.vtkhdf") if (own / f).exists()]
            report.view = found[0] if found else FIXTURES / "cylinder_view" / "case.vtm"
        return report

    def capabilities(self) -> Capabilities:
        return capabilities_from_help(self.help_text("check"), self.help_text("ctl"))

    # A build older than the session's catalogs: every request falls back.
    def units_catalog(self) -> dict[str, Any] | None:
        return None

    def boundary_values(self, input_file: Path, text: str | None, out_dir: Path) -> dict[str, Any] | None:
        return None

    def case_files(self, input_file: Path, text: str | None = None) -> dict[str, Any] | None:
        return None

    def table_check(self, table: Path) -> dict[str, Any] | None:
        """`table check --format json` as the build gives it; None (a build without it) unless set."""
        return fixture_json(self.table_fixture) if self.table_fixture else None

    def gas_models(self, input_file: Path) -> dict[str, Any] | None:
        """`list models` as the build gives it, with the input's model; None (a build without it) unless set."""
        if not self.models_fixture:
            return None
        data = fixture_json(self.models_fixture)
        physics = tomllib.loads(input_file.read_text(encoding="utf-8")).get("physics", {})
        chemistry = tomllib.loads(input_file.read_text(encoding="utf-8")).get("chemistry")
        gas = physics.get("gas", "perfect")
        enabled = not isinstance(chemistry, dict) or chemistry.get("enabled", True)
        reacting = isinstance(chemistry, dict) and enabled
        data["current"] = {
            "mixture": "finite_rate" if reacting else "frozen",
            "flamelet": "flamelet" if enabled else "frozen_flamelet",
        }.get(gas, gas)
        return data

    def restart_convert(
        self, restart: Path, input_file: Path, out: Path | None = None, accept: str = ""
    ) -> dict[str, Any] | None:
        self.converts.append({"restart": str(restart), "out": str(out) if out else "", "accept": accept})
        if not self.convert_fixture:
            return None
        if out is not None:
            out.write_bytes(restart.read_bytes() + b"converted\n")
        return fixture_json(self.convert_fixture)

    def file_info(self, path: Path) -> dict[str, Any]:
        return {"schema": "mallard-file-info", "kind": "restart"}

    def list_species(self, input_file: Path) -> Species | None:
        """A mixture's species from its mechanism (the h2o2 mechanism's, whatever file it names), as
        `list species` gives them; none for a single gas."""
        physics = tomllib.loads(input_file.read_text(encoding="utf-8")).get("physics", {})
        if physics.get("gas") != "mixture":
            return Species([])
        return Species(list(H2O2_SPECIES))

    def list_fields(self, input_file: Path | None = None) -> dict[str, Any] | None:
        """`list fields` as the build gives it for the cylinder (any case) and without an input."""
        return fixture_json("cylinder_fields.json" if input_file else "field_catalog.json")

    def resolve(self, input_file: Path) -> dict[str, Any] | None:
        """`mallard input resolve`, as the captured resolutions of the cylinder under each preset give it: the
        preset's keys (the default's without a preset or a reconstruction table) under the input's own."""
        data = tomllib.loads(input_file.read_text(encoding="utf-8"))
        name = preset_of(data)
        base = copy.deepcopy(fixture_json("preset_resolutions.json")[name or "none"])
        numerics = data.get("numerics", {})
        merged = {**base["numerics"], **{k: v for k, v in numerics.items() if k != "face_reconstruction"}}
        merged["face_reconstruction"] = {
            **base["numerics"]["face_reconstruction"],
            **numerics.get("face_reconstruction", {}),
        }
        if not name:
            merged.pop("preset", None)
        run = dict(data.get("run", {}))
        if "cfl" not in run and "dt" not in run and base["run"]["cfl"] is not None:
            run["cfl"] = base["run"]["cfl"]
        return {**data, "numerics": merged, "run": run}

    def preset_line(self, input_file: Path) -> str | None:
        self.setups.append("preset line")
        data = tomllib.loads(input_file.read_text(encoding="utf-8"))
        name = preset_of(data)
        if not name:
            return None
        numerics = data.get("numerics", {})
        sets = {
            f"numerics.{k}": v
            for k, v in numerics.items()
            if k in ("riemann_solver", "convective_flux", "time_integrator")
        }
        sets |= {f"numerics.face_reconstruction.{k}": v for k, v in numerics.get("face_reconstruction", {}).items()}
        sets |= {f"run.{k}": v for k, v in data.get("run", {}).items() if k in ("cfl", "dt")}
        notes = [] if "preset" in numerics else ["the default since 0.10.0"]
        if sets:
            notes.append("the input sets " + ", ".join(f"{k} = {json.dumps(v)}" for k, v in sets.items()))
        return name + (f" ({'; '.join(notes)})" if notes else "")

    def close(self) -> None:
        pass

    def supersede(self, name: str) -> None:
        """No command of the fake runs long enough to stop."""

    def help_text(self, command: str) -> str:
        path = FIXTURES / f"{command}_help.txt"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    def initial_state(self, input_file: Path, out_dir: Path) -> Path:
        """The cylinder's captured initial state, copied into out_dir as Mallard would write it there."""
        self.initials = getattr(self, "initials", 0) + 1
        out_dir.mkdir(parents=True, exist_ok=True)
        return Path(shutil.copy(FIXTURES / "cylinder_analysis" / "initial_000000.vtu", out_dir / "initial_000000.vtu"))

    def analyze(self, input_file: Path, out_dir: Path) -> Analysis:
        """The cylinder's captured `check --view --mesh-fields --initial`, copied into out_dir."""
        shutil.copytree(FIXTURES / "cylinder_analysis", out_dir, dirs_exist_ok=True)
        report = CheckReport.from_json(json.loads((out_dir / "check.json").read_text(encoding="utf-8")))
        return analysis_of(report, out_dir)


CAMPAIGNS = FIXTURES / "campaign"


def campaign_fixture(name: str, root: Path) -> dict[str, Any]:
    """A captured answer of `mallard campaign` (tests/fixtures/campaign/), its paths moved under `root`."""
    text = (CAMPAIGNS / name).read_text(encoding="utf-8").replace("@ROOT@", str(root))
    data: dict[str, Any] = json.loads(text)
    return data


def fresh_status(data: dict[str, Any]) -> dict[str, Any]:
    """A status of the same points before any ran."""
    empty = dict.fromkeys(("step", "t", "wall", "outcome", "reason", "job"))
    return data | {"points": [p | empty | {"status": "pending", "attempts": 0} for p in data["points"]]}


def campaign_error(command: str, path: Path, section: str | None, key: str | None, message: str) -> dict[str, Any]:
    """`mallard-campaign-error` as `--format json` prints it."""
    error = {"file": str(path), "section": section, "key": key, "line": None, "message": message}
    return {"schema": "mallard-campaign-error", "version": 1, "command": command, "errors": [error]}


class FakeCampaigns:
    """`mallard campaign` for FakeMallard, from the captured re_sweep (the cylinder at five Reynolds numbers) and
    mesh_study (a wave on three meshes at two amplitudes) campaigns. `stage` is how far re_sweep has run: `fresh`,
    `mid` (two running, three pending) or `done`; a driver started moves it to `mid`, then `done` when it exits.
    `errors` maps text in the campaign file to the (section, key, message) of the error Mallard would report for
    it; `keys` is the catalog (None: a Mallard without `campaign keys`)."""

    def __init__(self) -> None:
        self.stage = "fresh"
        self.errors: dict[str, tuple[str, str, str]] = {"values = []": ("axis[0]", "values", "is empty")}
        self.calls: list[list[str]] = []
        self.driver: Driver | None = None
        self.driver_seconds = 0.6
        self.ctl: list[str] = []
        self.keys: dict[str, Any] | None = json.loads((CAMPAIGNS / "keys.json").read_text(encoding="utf-8"))

    def campaign(
        self, command: str, path: Path, args: Sequence[str] = ()
    ) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        self.calls.append([command, path.name, *args])
        text = path.read_text(encoding="utf-8")
        for needle, (section, key, message) in self.errors.items():
            if needle in text:
                return None, campaign_error(command, path, section, key, message)
        name = "mesh_study" if 'kind = "mesh"' in text else "re_sweep"
        root = path.parent
        if self.driver is not None:
            self.stage = "mid" if self.driver.running else "done"
        if command == "plan":
            data = campaign_fixture(f"{name}.plan.json", root)
            if "--dry-run" in args:
                return data | {"dry_run": True}, {}
            for p in data["points"]:
                d = Path(p["directory"])
                d.mkdir(parents=True, exist_ok=True)
                record = {"schema": "mallard-campaign-point", "version": 1, **p}
                (d / "point.json").write_text(json.dumps(record), encoding="utf-8")
                (d / "input.toml").write_text("[run]\nt_stop = 200.0\n", encoding="utf-8")
            if name == "re_sweep":
                for p in data["points"][:2]:
                    (Path(p["directory"]) / "mallard.out").write_text(
                        (CAMPAIGNS / "re_sweep.mallard.out").read_text(encoding="utf-8"), encoding="utf-8"
                    )
            return data, {}
        if command == "status":
            if name == "mesh_study":
                return campaign_fixture("mesh_study.status.json", root), {}
            done = campaign_fixture("re_sweep.status_done.json", root)
            if self.stage == "fresh":
                return fresh_status(done), {}
            return (campaign_fixture("re_sweep.status_mid.json", root) if self.stage == "mid" else done), {}
        if command == "results":
            return campaign_fixture(f"{name}.results.json", root), {}
        if command == "convergence":
            if name == "re_sweep":
                message = 'the campaign has 0 refinement axes (kind = "mesh" or "time"): add one'
                return None, campaign_error(command, path, "axis", None, message)
            return campaign_fixture("mesh_study.conv.json", root), {}
        return None, campaign_error(command, path, None, None, f"unknown command {command}")

    def campaign_driver(self, path: Path, args: Sequence[str] = ()) -> Driver:
        """A driver printing the captured run's events as `run --format jsonl` does, the last its final status."""
        self.calls.append(["run", path.name, *args])
        text = (CAMPAIGNS / "re_sweep.events.jsonl").read_text(encoding="utf-8").replace("@ROOT@", str(path.parent))
        done = {"type": "done", "exit_status": 0, **campaign_fixture("re_sweep.status_done.json", path.parent)}
        lines = [*text.splitlines(), json.dumps(done)]
        script = (
            "import time\n"
            f"for line in {lines!r}:\n"
            f"    print(line, flush=True); time.sleep({self.driver_seconds / max(len(lines), 1)})\n"
        )
        argv = [sys.executable, "-c", script]
        proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=path.parent)
        self.driver = Driver(proc, ["mallard", "campaign", "run", path.name, "--format", "jsonl", *args])
        self.stage = "mid"
        return self.driver


class RequestsMallard(FakeMallard):
    """A build with the session's newer requests: the case's files (its mesh missing) and a restart this build
    refuses, as `case.files` and `file.info` answer them."""

    REFUSAL = "Restart file holds a 2D run, but Mallard was built with Mallard_DIM = 3."

    def case_files(self, input_file: Path, text: str | None = None) -> dict[str, Any] | None:
        root = input_file.parent
        return {
            "schema": "mallard-case-files",
            "version": 1,
            "input": input_file.name,
            "complete": True,
            "files": [
                {"role": "input", "path": input_file.name, "resolved": str(input_file), "exists": True, "bytes": 1890},
                {"role": "mesh", "path": "missing.msh", "resolved": str(root / "missing.msh"), "exists": False,
                 "bytes": None},
            ],
        }  # fmt: skip

    def file_info(self, path: Path) -> dict[str, Any]:
        return {"schema": "mallard-file-info", "kind": "restart", "continuable": False,
                "incompatibilities": [self.REFUSAL]}  # fmt: skip

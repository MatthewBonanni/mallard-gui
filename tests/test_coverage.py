"""What the GUI exposes of Mallard, against what Mallard has: every key of its key catalog is bound to a control
of the inspector, every input of the catalog survives having each shown value written back through its control
and saved, and every Python tool of its `tools/` maps to a GUI action. What is not exposed is excused, with a
reason, in `coverage_allowlist.toml`: that list is the to-do list, and each check prints its coverage.

The source tree comes from the build (a build run in place, or `$MALLARD_DATA_DIR`), so the catalog, the
inputs and the tools are those of the same commit."""

from __future__ import annotations

import ast
import contextlib
import importlib
import json
import math
import os
import shutil
import tomllib
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import tomlkit

from mallard_gui.executables import Executables
from mallard_gui.input_doc import InputDocument, parse_path
from mallard_gui.mallard import KeyInfo, Mallard, MallardError, find_mallard
from mallard_gui.presets import SetupError
from mallard_gui.session import Session, catalog_path
from mallard_gui.setup import regions as setup_regions

pytestmark = pytest.mark.mallard

ALLOWLIST = Path(__file__).parent / "coverage_allowlist.toml"
# A raw TOML box or a read-only line shows a key but is not a control for it; a link row stands for a table.
NOT_CONTROLS = {"toml", "readonly"}
# tools/ by Mallard's own grouping: the package `mallard/` is a library, `dev/` and `docs/` are its developer tools.
NOT_TOOLS = {"mallard", "dev", "docs"}
# `input resolve` sets the case up, mesh and all: an input whose mesh takes longer counts as not resolved here.
RESOLVE_SECONDS = 30.0


def allowlist() -> dict[str, Any]:
    return tomllib.loads(ALLOWLIST.read_text(encoding="utf-8"))


@pytest.fixture(scope="module")
def mallard() -> Mallard:
    try:
        return Mallard(find_mallard(), threads=2, timeout=RESOLVE_SECONDS)
    except MallardError:
        pytest.skip("no mallard build: set MALLARD or put mallard on PATH")


@pytest.fixture(scope="module")
def source(mallard: Mallard) -> Path:
    root = mallard.data_dir() or Path(os.environ.get("MALLARD_DATA_DIR", "/nonexistent"))
    if not (root / "examples").is_dir() or not (root / "tools").is_dir():
        pytest.skip("needs Mallard's source tree: a build run in place, or MALLARD_DATA_DIR naming the checkout")
    return root


@pytest.fixture(scope="module")
def catalog(mallard: Mallard) -> dict[str, Any]:
    out = mallard.run(["list", "keys", "--format", "json"], cwd=Path.cwd())
    assert out.returncode == 0, out.stderr
    keys: dict[str, Any] = json.loads(out.stdout)["keys"]
    return keys


def report(capsys: pytest.CaptureFixture[str], title: str, covered: int, total: int, lines: list[str]) -> None:
    with capsys.disabled():
        print(f"\n{title}: {covered} of {total} ({100 * covered / max(total, 1):.0f}%)")
        for line in lines:
            print(f"  {line}")


# 1. Catalog keys


def catalog_key(s: Session, path: str) -> str:
    """A row's path as the catalog names it: indices dropped, a named entry's name as `<name>`."""
    out: list[str] = []
    doc: list[str] = []
    for seg in parse_path(path):
        if isinstance(seg, str):
            out.append("<name>" if doc and s.is_named(".".join(doc)) else seg)
            doc.append(seg)
    return ".".join(out)


def skeleton(s: Session, keys: list[str]) -> dict[str, Any]:
    """An input with every table the catalog has, empty ones included, and one entry in every array of tables and
    named table (an array entry named when its table takes a `name`), so the inspector has a page for every key."""
    root: dict[str, Any] = {}
    for key in keys:
        node, doc = root, []
        for seg in key.split(".")[:-1]:
            if seg.startswith("<"):
                node, seg = node.setdefault("x", {}), "x"
                doc.append(seg)
                continue
            doc.append(seg)
            prefix = ".".join(doc)
            if s.is_array(prefix):
                node = node.setdefault(seg, [{"name": "x"} if f"{catalog_path(prefix)}.name" in s.general else {}])[0]
            else:
                node = node.setdefault(seg, {})
    return root


def controls(s: Session) -> dict[str, set[str]]:
    """The widgets the inspector offers for each catalog key, over every page of the case tree, in 2D and 3D: a
    row's widget, `composition` for a composition's species, `feature` for a feature's switch, `group` for a
    table's own group."""
    found: dict[str, set[str]] = {}
    nodes = [n["id"] for n in s.tree()]
    for dim in (2, 3):
        s.dim = dim
        for nid in nodes:
            for g in s.properties(nid)["groups"]:
                with contextlib.suppress(ValueError):  # a group titled, not a table's ("Zone")
                    found.setdefault(catalog_key(s, g["id"].split("#")[0]), set()).add("group")
                if g["feature"].get("key"):
                    found.setdefault(catalog_key(s, g["feature"]["key"]), set()).add("feature")
                for r in g["rows"]:
                    if r["widget"] == "oneof":  # the selector offers the keys of the branches it hides
                        sel = r["oneof"]
                        sets = s.alternatives(sel["table"])[sel["n"]]
                        hidden = [k for i in sel["branches"] if i != sel["active"] for k in sets[i]]
                        for k in hidden:
                            found.setdefault(catalog_key(s, f"{sel['table']}.{k}"), set()).add("oneof")
                        continue
                    path = r["path"]
                    if not path or ":" in path.split(".")[0]:
                        continue
                    if r["widget"] == "composition":
                        found.setdefault(catalog_key(s, r["comp"]["table"]), set()).add("composition")
                        continue
                    widget = "readonly" if r["readonly"] else r["widget"]
                    found.setdefault(catalog_key(s, path), set()).add(widget)
    return found


def bound(key: str, found: dict[str, set[str]], containers: set[str], named: set[str]) -> bool:
    """A table is bound when it has a group or a link; a value when it has a control, a composition's species
    when its table has the composition editor, and an entry of a named table (`units.n_m`: a name some input
    chose) when that table has its group, which edits and adds its entries."""
    parts = key.split(".")
    for n in (1, 2):  # `initialize.X` and `initialize.X.N2`: the editor of `initialize`
        if len(parts) > n and parts[-n] in ("X", "Y") and "composition" in found.get(".".join(parts[:-n]), ()):
            return True
    table = key.rpartition(".")[0]
    if table in named and not parts[-1].startswith("<"):
        return "group" in found.get(table, set())
    widgets = found.get(key, set())
    if key in containers:
        return bool(widgets & {"group", "readonly"})
    return bool(widgets - NOT_CONTROLS)


def inspector_bindings(mallard: Mallard, tmp_path: Path) -> tuple[dict[str, KeyInfo], dict[str, set[str]]]:
    general, failed = mallard.list_keys(None)
    assert general, failed
    (tmp_path / "input.toml").write_text("", encoding="utf-8")
    s = Session(tmp_path, mallard)
    s.general = s.catalog = general
    s.build_fields = s.case_fields = mallard.list_fields(None)
    (tmp_path / "input.toml").write_text(tomlkit.dumps(skeleton(s, sorted(general))), encoding="utf-8")
    s.doc = InputDocument(tmp_path / "input.toml")
    for dim, kinds in ((2, setup_regions.REGION_TYPES_2D), (3, setup_regions.REGION_TYPES_3D)):
        for kind in kinds:  # Add region: each type's starting table
            setup_regions.add_region(s.doc, kind, dim, [0.0, 1.0] * dim, f"{kind}{dim}")
    return general, controls(s)


def test_every_catalog_key_has_a_control_or_a_reason(
    mallard: Mallard, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A key Mallard adds that the inspector does not offer, or a control the GUI drops, fails until it gets a
    control or a reason; an excused key that gets a control fails until its excuse goes."""
    general, found = inspector_bindings(mallard, tmp_path)
    excused: dict[str, str] = allowlist()["keys"]
    containers = {k.rpartition(".")[0] for k in general}
    named = {k for k, info in general.items() if info.form == "named"}
    unbound = {k for k in general if not bound(k, found, containers, named)}
    assert all(r.strip() for r in excused.values()), "every excuse has a reason"
    report(
        capsys,
        "Catalog keys with a GUI control",
        len(general) - len(unbound),
        len(general),
        [f"excused, not in this build's catalog: {k}" for k in sorted(set(excused) - set(general))],
    )
    assert sorted(unbound - set(excused)) == [], "keys with no control: bind them or excuse them in the allowlist"
    assert sorted(set(excused) & set(general) - unbound) == [], "excused keys that have a control now"


# 2. Round trip


def mirror(root: Path, rel: Path, dest: Path) -> Path:
    """`root/rel` as a copy at `dest/rel`, every other entry on the way linked, so its relative paths
    (`../../mechanisms`) hold and nothing is written in the source tree; returns the copy."""
    here, there = root, dest
    for part in rel.parts:
        there.mkdir(exist_ok=True)
        for entry in here.iterdir():
            if entry.name != part:
                (there / entry.name).symlink_to(entry)
        here, there = here / part, there / part
    shutil.copyfile(here, there)
    return there


def flat(value: Any, prefix: str = "") -> Iterator[tuple[str, Any]]:
    if isinstance(value, dict):
        for k, v in value.items():
            yield from flat(v, f"{prefix}.{k}" if prefix else k)
    elif isinstance(value, list) and value and all(isinstance(e, dict) for e in value):
        for i, v in enumerate(value):
            yield from flat(v, f"{prefix}[{i}]")
    else:
        yield prefix, value


def same(a: Any, b: Any) -> bool:
    """Equal as Mallard reads them: a number given as a string (`p = "1.0e5"`) is that number."""
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(same(x, y) for x, y in zip(a, b, strict=True))
    if isinstance(a, str) != isinstance(b, str) and not isinstance(a, (bool, list, dict)):
        text, num = (a, b) if isinstance(a, str) else (b, a)
        try:
            return (
                isinstance(num, (int, float))
                and not isinstance(num, bool)
                and math.isclose(float(text), num, rel_tol=0, abs_tol=0)
            )
        except ValueError:
            return False
    return bool(a == b)


def write_back(s: Session) -> list[tuple[str, str]]:
    """Every value the inspector shows, written back through its control as shown; the rows a control refuses
    its own shown value, with why."""
    refused = []
    for node in s.tree():
        for g in s.properties(node["id"])["groups"]:
            for r in g["rows"]:
                path, widget = r["path"], r["widget"]
                if not r["set"] or r["readonly"] or not path or ":" in path.split(".")[0]:
                    continue
                try:
                    if widget == "quantity":
                        s.set_value(path, r["number"], r["unit_choice"])
                    elif widget == "vector":
                        errors = s.set_vector(path, r["vector"]["values"], r["vector"]["unit"])
                        if any(errors):
                            raise ValueError("; ".join(e for e in errors if e))
                    elif widget == "points":
                        errors2 = s.set_points(path, r["points"]["rows"], r["points"]["unit"])
                        if any(any(e) for e in errors2):
                            raise ValueError("a component is refused")
                    elif widget == "fields":
                        s.set_fields(path, [f["name"] for f in r["fields"]])
                    elif widget == "composition":
                        for e in r["comp"]["entries"]:
                            s.set_fraction(r["comp"]["table"], e["species"], e["value"])
                    else:
                        s.set_value(path, r["value"])
                except (ValueError, KeyError) as e:
                    refused.append((path, str(e)))
    return refused


def round_trip(mallard: Mallard, root: Path, rel: str, tmp: Path, general: dict[str, KeyInfo]) -> list[str] | None:
    """The keys of an input whose value changes, or that are lost or added, when the GUI writes back every value
    it shows and saves (`mallard input resolve` before and after); None when Mallard does not resolve the
    input where it is (a file it names is made by running another case, a build of the other dimension)."""
    case = mirror(root, Path(rel), tmp)
    try:
        before = mallard.resolve(case)
    except (MallardError, SetupError):
        return None
    if before is None:
        return None
    s = Session(case.parent, mallard, case.name, Executables(front=mallard.executable))
    s.general = s.catalog = general
    s.build_fields = s.case_fields = mallard.list_fields(None)
    problems = [f"{catalog_path(p)}: refused: {why}" for p, why in write_back(s)]
    s.save()
    after = dict(flat(mallard.resolve(case) or {}))
    for path, value in flat(before):
        if path not in after:
            problems.append(f"{catalog_path(path)}: lost")
        elif not same(value, after.pop(path)):
            problems.append(f"{catalog_path(path)}: changed")
    problems += [f"{catalog_path(p)}: added" for p in after]
    return problems


def test_every_input_survives_the_gui_writing_back_what_it_shows(
    mallard: Mallard, source: Path, catalog: dict[str, Any], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Every input of the catalog (examples, tutorials, the catalog's own): each value the inspector shows is
    written back through its control, the input saved, and `mallard input resolve` must give what it gave for
    the original. A key the GUI loses, changes, adds or refuses is excused by its catalog path or fails."""
    general, _ = mallard.list_keys(None)
    assert general
    inputs = sorted({p for e in catalog.values() for p in e.get("set_in", [])})
    excused: dict[str, str] = allowlist()["round_trip"]
    unexcused: dict[str, list[str]] = {}
    seen: set[str] = set()
    checked = clean = 0
    for n, rel in enumerate(inputs):
        problems = round_trip(mallard, source, rel, tmp_path / str(n), general)
        if problems is None:
            continue
        checked += 1
        clean += not problems
        for p in problems:
            key = p.split(":", 1)[0]
            seen.add(key)
            if key not in excused:
                unexcused.setdefault(rel, []).append(p)
    report(
        capsys,
        "Inputs unchanged by the GUI's round trip",
        clean,
        checked,
        [
            f"{len(inputs) - checked} of {len(inputs)} inputs not resolved here (another case's output, the other "
            "dimension's build, a missing file)",
            *(f"excused, no longer differs: {k}" for k in sorted(set(excused) - seen)),
        ],
    )
    assert all(r.strip() for r in excused.values()), "every excuse has a reason"
    assert unexcused == {}, "keys the GUI loses or changes on save: fix them or excuse them in the allowlist"


# 3. Python tools


def tool_commands(tools: Path) -> list[str]:
    """Mallard's Python tools as their parsers define them: each script of `tools/<step>/` run as a program, and
    `script command` for each command of an argparse parser's subparsers."""
    out = []
    for script in sorted(tools.glob("*/*.py")):
        if script.parent.name in NOT_TOOLS or script.name.startswith("_"):
            continue
        tree = ast.parse(script.read_text(encoding="utf-8"))
        name = f"{script.parent.name}/{script.name}"
        main = any(
            isinstance(node, ast.If) and "__main__" in ast.unparse(node.test) for node in tree.body
        ) or "sys.argv" in ast.unparse(tree)
        commands = [
            str(node.args[0].value)
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "add_parser"
            and node.args
            and isinstance(node.args[0], ast.Constant)
        ]
        if commands:
            out += [f"{name} {c}" for c in commands]
        elif main:
            out.append(name)
    return out


def test_every_python_tool_maps_to_a_gui_action_or_a_reason(source: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A tool or command Mallard adds fails until the GUI has an action for it or a reason; an action named for
    one must exist in the GUI."""
    commands = tool_commands(source / "tools")
    assert commands, "no tools found: tools/ moved?"
    cli = allowlist()["cli"]
    actions: dict[str, str] = cli["actions"]
    excused: dict[str, str] = cli["excused"]
    for tool, target in actions.items():
        module, _, attr = target.partition(":")
        obj: Any = importlib.import_module(module)
        for part in attr.split("."):
            assert hasattr(obj, part), f"{tool}: the GUI has no {target}"
            obj = getattr(obj, part)
    report(
        capsys,
        "Python tools with a GUI action",
        sum(c in actions for c in commands),
        len(commands),
        [f"listed, not in this checkout: {k}" for k in sorted((set(actions) | set(excused)) - set(commands))],
    )
    assert not set(actions) & set(excused), "a tool is either mapped or excused"
    assert all(r.strip() for r in excused.values()), "every excuse has a reason"
    assert [c for c in commands if c not in actions and c not in excused] == [], (
        "tools with no GUI action: map them or excuse them in the allowlist"
    )

"""Campaigns: one case run at many points of a parameter space, declared in a campaign file and driven by
`mallard campaign` (plan, run, status, results, convergence), whose JSON is all the GUI knows of a campaign.

The file is edited as a document (tomlkit), so comments and layout survive. What its keys mean comes from
Mallard's campaign guide: Mallard has no catalog of campaign keys to read them from.
TODO(campaign key catalog): the form from `mallard campaign keys --format json` once Mallard has one.
"""

from __future__ import annotations

import json
import math
import os
import re
import signal
import subprocess
import threading
import tomllib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import tomlkit
from tomlkit.items import AoT, Table

from .input_doc import display_value, format_value, parse_value
from .plots import Curve
from .tomlio import write_atomic

DOCS = "docs/guide/campaigns.md"
POINT_FILE = "point.json"
STATUS_FILE = "campaign.status.json"
LOG_FILE = "mallard.out"
LAUNCHERS = ("local", "slurm", "pbs", "kubernetes")
DESIGNS = ("product", "latin-hypercube", "sobol")
KINDS = ("parameter", "mesh", "time")
REDUCTIONS = ("mean", "last", "min", "max", "rms", "std", "amplitude", "frequency")
LOCAL_ONLY = ("ranks", "mpirun", "threads", "args")
SCHEDULER_ONLY = ("script", "submit_args", "job_prefix", "container_root")


@dataclass(frozen=True)
class Key:
    """A key of the campaign file: its form control (`text`, `number`, `integer`, `bool`, `select`, `array`,
    `pairs` for a table of keys and values, `value` for a number or an expression), and its guide entry."""

    key: str
    kind: str
    help: str
    default: str = ""
    choices: tuple[str, ...] = ()
    required: bool = False
    anchor: str = ""


GENERAL = (
    Key("base", "text", "The input file every point starts from, relative to the campaign file", required=True),
    Key("template", "text", "Instead of base: a mallard new template, made once into DIRECTORY/_base"),
    Key("quick", "bool", "With template: its quick version", "false"),
    Key("prepare", "text", "A shell command run once in the base case's directory before planning (its mesh)"),
    Key("directory", "text", "Where the point directories go", "points"),
    Key(
        "links",
        "array",
        "Files or shell patterns of the base directory each point links to",
        "what mallard files lists",
    ),
)
AXIS = (
    Key("name", "text", "The axis; also the solver key it sets when it has no set", required=True),
    Key("kind", "select", "parameter, or a refinement axis: mesh (relative cell sizes) or time", "parameter", KINDS),
    Key("values", "array", "The values: numbers, strings or booleans", anchor="axes-axis"),
    Key("range", "array", "Instead of values: [low, high], with n points in a product design, or sampled"),
    Key("n", "integer", "Points of a range in a product design"),
    Key("spacing", "select", "log: a range spaced, sampled and measured by its logarithm", "linear", ("linear", "log")),
    Key("set", "pairs", "Solver keys and their values: numbers, lists, arithmetic of the axes (0.2 / Re) or text"),
    Key("command", "text", "A shell command run in each point's directory when it is written (its mesh)"),
)
DESIGN = (
    Key("type", "select", "Every combination of the axes, or n samples of the range axes", "product", DESIGNS),
    Key("n", "integer", "Samples of a sampled design (a power of two for Sobol)"),
    Key("seed", "integer", "The Latin hypercube's random seed", "1"),
)
RUN = (
    Key("launcher", "select", "Where the points run", "local", LAUNCHERS),
    Key("concurrency", "integer", "Points running (or jobs queued) at once", "1"),
    Key("retries", "integer", "Runs again of a failed point, from its newest restart", "0"),
    Key("ranks", "integer", "MPI ranks per point, under mpirun", "1"),
    Key("mpirun", "text", "The MPI launcher command", "mpirun"),
    Key("threads", "integer", "--kokkos-num-threads of each point", "every core"),
    Key("args", "array", "More arguments for mallard", "[]"),
    Key("script", "text", "The job script each point runs, a copy of one of Mallard's tools/jobs/"),
    Key("submit_args", "array", "More arguments for sbatch, qsub or kubectl", "[]"),
    Key("job_prefix", "text", "Job names are PREFIX-POINT", "mallard"),
    Key("container_root", "text", "The campaign directory's path in the container"),
    Key("poll", "number", "Seconds between checks of the running points", "0.2 local, 15 schedulers"),
)
QOI = (
    Key("name", "text", "The QoI's column in the results table", required=True),
    Key("file", "text", "A CSV file a run writes, relative to its directory: forces, integrals, probes", required=True),
    Key("value", "text", "An expression of the file's columns and the axes", required=True),
    Key("reduce", "select", "How the window's samples become one number", "mean", REDUCTIONS),
    Key("window", "array", '[start, end]: times, "stationary" as the start, "end" as the end', "the whole run"),
    Key("scale", "value", "Multiplies the result: a number or an expression of the axes", "1"),
)
CONTINUATION = (
    Key("weights", "pairs", "How much each axis counts in the distance between points", "1 each"),
    Key("degree", "integer", "The remap's degree", "the remap's"),
    Key("limiter", "text", "The remap's limiter", "the remap's"),
)
SECTION_KEYS: dict[str, tuple[Key, ...]] = {
    "general": GENERAL,
    "axis": AXIS,
    "design": DESIGN,
    "run": RUN,
    "qoi": QOI,
    "continuation": CONTINUATION,
}
ANCHORS = {
    "general": "the-campaign-file",
    "axis": "axes-axis",
    "design": "designs-design",
    "run": "running-run",
    "qoi": "quantities-of-interest-qoi",
    "continuation": "continuation",
}


class CampaignFileError(ValueError):
    pass


def is_campaign(path: Path) -> bool:
    """A TOML file with axes and a base case: a campaign file, not an input."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return False
    return "axis" in data and ("base" in data or "template" in data)


def find_campaigns(root: Path) -> list[Path]:
    return sorted(p for p in root.glob("*.toml") if not p.name.startswith(".") and is_campaign(p))


def new_campaign_text(base: str, threads: int) -> str:
    """A campaign of the case with one axis to fill in."""
    return (
        "# A parameter study of the case: mallard campaign plan, run, status, results and convergence\n"
        f"# ({DOCS}).\n"
        f"base = {format_value(base)}\n"
        'directory = "points"\n\n'
        "[run]\n"
        "concurrency = 1\n"
        f"threads = {threads}\n\n"
        "[[axis]]\n"
        'name = "x"\n'
        "values = [1, 2]\n"
        "set = {}\n"
    )


@dataclass
class Section:
    """A node of the campaign tree: `general`, `design`, `run`, `continuation`, `axes`, `axis:I`, `qois`,
    `qoi:I`."""

    id: str
    label: str
    note: str = ""
    kind: str = ""

    @property
    def table(self) -> str:
        return self.id.split(":")[0]

    @property
    def index(self) -> int | None:
        return int(self.id.split(":")[1]) if ":" in self.id else None


class CampaignDoc:
    """A campaign file being edited: a tomlkit document, saved atomically, with undo."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.saved = path.read_text(encoding="utf-8") if path.exists() else ""
        self.doc = self._parse(self.saved)
        self._undo: list[str] = []
        self._redo: list[str] = []

    @staticmethod
    def _parse(text: str) -> tomlkit.TOMLDocument:
        try:
            return tomlkit.parse(text)
        except tomlkit.exceptions.ParseError as e:
            raise CampaignFileError(str(e)) from None

    @property
    def text(self) -> str:
        return tomlkit.dumps(self.doc)

    @property
    def edited(self) -> bool:
        return self.text != self.saved

    @property
    def data(self) -> dict[str, Any]:
        return self.doc.unwrap()

    def save(self) -> None:
        write_atomic(self.path, self.text)
        self.saved = self.text

    def revert(self) -> None:
        self._edit(lambda: self._replace(self.saved))

    def set_text(self, text: str) -> None:
        """The whole file as typed; an error leaves the document as it was."""
        self._parse(text)
        self._edit(lambda: self._replace(text))

    def _replace(self, text: str) -> None:
        self.doc = self._parse(text)

    def _edit(self, change: Callable[[], None]) -> None:
        before = self.text
        change()
        if self.text != before:
            self._undo.append(before)
            self._redo.clear()

    def undo(self) -> bool:
        if not self._undo:
            return False
        self._redo.append(self.text)
        self.doc = self._parse(self._undo.pop())
        return True

    def redo(self) -> bool:
        if not self._redo:
            return False
        self._undo.append(self.text)
        self.doc = self._parse(self._redo.pop())
        return True

    @property
    def can_undo(self) -> bool:
        return bool(self._undo)

    @property
    def can_redo(self) -> bool:
        return bool(self._redo)

    # The tree

    def sections(self) -> list[Section]:
        data = self.data
        out = [Section("general", "General", str(data.get("base") or data.get("template") or ""), "general")]
        axes = data.get("axis") or []
        out.append(Section("axes", "Axes", str(len(axes)), "group"))
        for i, a in enumerate(axes):
            out.append(Section(f"axis:{i}", str(a.get("name") or f"axis {i + 1}"), axis_summary(a), "axis"))
        design = data.get("design") or {}
        out.append(Section("design", "Design", str(design.get("type", "product")), "design"))
        run = data.get("run") or {}
        out.append(Section("run", "Run", str(run.get("launcher", "local")), "run"))
        qois = data.get("qoi") or []
        out.append(Section("qois", "Quantities of interest", str(len(qois)), "group"))
        for i, q in enumerate(qois):
            out.append(Section(f"qoi:{i}", str(q.get("name") or f"qoi {i + 1}"), str(q.get("reduce", "mean")), "qoi"))
        on = "continuation" in data
        out.append(Section("continuation", "Continuation", "on" if on else "off", "continuation"))
        return out

    def table(self, section: str, create: bool = False) -> Any:
        """The tomlkit container of a section (None if absent and not `create`)."""
        name, _, index = section.partition(":")
        if name == "general":
            return self.doc
        if index:
            arr = self.doc.get(name)
            return arr[int(index)] if arr is not None and int(index) < len(arr) else None
        if name not in self.doc and create:
            self.doc.add(name, tomlkit.table())
        return self.doc.get(name)

    def value(self, section: str, key: str) -> Any:
        t = self.table(section)
        return None if t is None or key not in t else t[key].unwrap() if hasattr(t[key], "unwrap") else t[key]

    def set(self, section: str, key: str, text: str) -> None:
        """A key's value as typed in its field; empty text removes the key."""
        spec = next((k for k in SECTION_KEYS[section.split(":")[0]] if k.key == key), None)
        if spec is None:
            raise CampaignFileError(f"{key}: not a key of {section}")
        text = text.strip()
        value = None if not text else _parse(spec, text)
        self._edit(lambda: self._assign(section, key, value))

    def _assign(self, section: str, key: str, value: Any) -> None:
        t = self.table(section, create=value is not None)
        if t is None:
            return
        if value is None:
            if key in t:
                del t[key]
            return
        item = tomlkit.item(value)
        if isinstance(item, Table):  # a table value stays inline (set = {...}), as the guide writes it
            inline = tomlkit.inline_table()
            inline.update(value)
            item = inline
        t[key] = item

    def set_pairs(self, section: str, key: str, pairs: Sequence[tuple[str, str]]) -> None:
        """A table of keys and values (an axis's `set`, continuation's `weights`), each value as typed."""
        table: dict[str, Any] = {}
        for k, v in pairs:
            k = k.strip()
            if not k:
                continue
            table[k] = parse_value(v) if v.strip() else ""
        self._edit(lambda: self._assign(section, key, table))

    def mode(self, section: str) -> str:
        """An axis's `values` or `range`."""
        t = self.table(section)
        return "range" if t is not None and "range" in t else "values"

    def set_mode(self, section: str, mode: str) -> None:
        """Switch an axis between a list of values and a range, keeping what can be kept."""

        def change() -> None:
            t = self.table(section)
            if t is None or mode == self.mode(section):
                return
            if mode == "range":
                values = [v for v in (t.get("values") or []) if isinstance(v, (int, float)) and not isinstance(v, bool)]
                low, high = (min(values), max(values)) if len(values) > 1 else (0.0, 1.0)
                if "values" in t:
                    del t["values"]
                t["range"] = tomlkit.item([low, high])
                if self.data.get("design", {}).get("type", "product") == "product":
                    t["n"] = max(len(values), 2)
            else:
                rng = t.get("range") or [0, 1]
                for k in ("range", "n", "spacing"):
                    if k in t:
                        del t[k]
                t["values"] = tomlkit.item(list(rng))

        self._edit(change)

    def add(self, kind: str) -> str:
        """A new axis or QoI at the end; its section id."""
        n = len(self.doc.get(kind) or [])

        def change() -> None:
            entry = tomlkit.table()
            if kind == "axis":
                entry.update({"name": f"x{n + 1}", "values": [1, 2]})
                entry["set"] = tomlkit.inline_table()
            else:
                entry.update({"name": f"q{n + 1}", "file": "", "value": "", "reduce": "mean"})
            if kind not in self.doc:
                self.doc.add(kind, tomlkit.aot())
            arr = self.doc[kind]
            assert isinstance(arr, AoT)
            arr.append(entry)

        self._edit(change)
        return f"{kind}:{n}"

    def remove(self, section: str) -> None:
        name, _, index = section.partition(":")

        def change() -> None:
            if index:
                arr = self.doc.get(name)
                if arr is None:
                    return
                del arr[int(index)]
                if not len(arr):
                    del self.doc[name]
            elif name in self.doc:
                del self.doc[name]

        self._edit(change)

    def duplicate(self, section: str) -> str:
        name, _, index = section.partition(":")
        arr = self.doc.get(name)
        if arr is None or not index:
            return section

        def change() -> None:
            copy = tomlkit.parse(tomlkit.dumps({"t": arr[int(index)]}))["t"]
            copy["name"] = f"{copy.get('name', name)}_copy"
            arr.append(copy)

        self._edit(change)
        return f"{name}:{len(arr) - 1}"

    def set_continuation(self, on: bool) -> None:
        def change() -> None:
            if on and "continuation" not in self.doc:
                self.doc.add("continuation", tomlkit.table())
            elif not on and "continuation" in self.doc:
                del self.doc["continuation"]

        self._edit(change)

    # The form

    def rows(self, section: str) -> list[dict[str, Any]]:
        """The keys of a section the form shows, each with its value as text, what leaving it out means, and
        whether it applies (the others Mallard refuses or ignores with these settings)."""
        name = section.split(":")[0]
        if name not in SECTION_KEYS:
            return []
        t = self.table(section)
        data = self.data
        out = []
        for k in SECTION_KEYS[name]:
            raw = None if t is None or k.key not in t else _unwrap(t[k.key])
            why = _why_not(name, k.key, raw, t, data)
            if why == "hidden":
                continue
            row: dict[str, Any] = {
                "key": k.key,
                "kind": k.kind,
                "help": k.help,
                "default": k.default,
                "choices": list(k.choices),
                "required": k.required,
                "set": raw is not None,
                "value": "" if raw is None else _shown(k, raw),
                "off": why,
            }
            if k.kind == "pairs":
                row["pairs"] = [{"k": a, "v": display_value(b)} for a, b in (raw or {}).items()]
            out.append(row)
        return out

    def axes(self) -> list[dict[str, Any]]:
        return [dict(a) for a in (self.data.get("axis") or [])]

    def qoi_names(self) -> list[str]:
        return [str(q.get("name", "")) for q in (self.data.get("qoi") or [])]


def _unwrap(item: Any) -> Any:
    return item.unwrap() if hasattr(item, "unwrap") else item


def _shown(k: Key, raw: Any) -> str:
    if k.kind == "bool":
        return "true" if raw else "false"
    return display_value(raw)


def _parse(k: Key, text: str) -> Any:
    if k.kind == "text":
        return parse_value(text, "string")
    if k.kind in ("integer", "number", "bool", "array"):
        return parse_value(text, k.kind)
    if k.kind == "select":
        if k.choices and text not in k.choices:
            raise CampaignFileError(f"{k.key}: {text!r} is not one of {', '.join(k.choices)}")
        return text
    if k.kind == "value":
        return parse_value(text)
    return parse_value(text)


def _why_not(name: str, key: str, raw: Any, t: Any, data: dict[str, Any]) -> str:
    """Why a key does not apply ("" if it does); "hidden" for the other side of a choice the form makes."""
    if name == "general" and key == "quick" and "template" not in data and raw is None:
        return "hidden"
    if name == "axis" and t is not None:
        has_range = "range" in t
        if key in ("range", "n", "spacing") and not has_range:
            return "hidden"
        if key == "values" and has_range:
            return "hidden"
        if key == "n" and data.get("design", {}).get("type", "product") != "product":
            return "a sampled design samples the range: leave n out"
    if name == "design":
        kind = (t or {}).get("type", "product") if t is not None else "product"
        if key == "n" and kind == "product":
            return "a product has every combination"
        if key == "seed" and kind != "latin-hypercube":
            return "only the Latin hypercube is random"
    if name == "run":
        launcher = (t or {}).get("launcher", "local") if t is not None else "local"
        if key in LOCAL_ONLY and launcher != "local":
            return f"for the local launcher; the job script sets how a {launcher} job runs"
        if key in SCHEDULER_ONLY and launcher == "local":
            return "for the slurm, pbs and kubernetes launchers"
        if key == "container_root" and launcher != "kubernetes":
            return "for the kubernetes launcher"
    return ""


def axis_summary(a: dict[str, Any]) -> str:
    kind = a.get("kind", "parameter")
    if "values" in a:
        vals = list(a["values"])
        text = ", ".join(_short(v) for v in vals[:4]) + (" …" if len(vals) > 4 else "")
    elif "range" in a:
        lo, hi = [*list(a["range"]), None, None][:2]
        text = f"{_short(lo)} … {_short(hi)}" + (f" ×{a['n']}" if "n" in a else "")
    else:
        text = ""
    return f"{kind} · {text}" if kind != "parameter" else text


def _short(v: Any) -> str:
    return f"{v:.4g}" if isinstance(v, float) else str(v)


# Mallard's answers


@dataclass
class Problem:
    """An error of the campaign file as Mallard reports it, placed at its section and key where it names them.

    TODO(campaign errors as JSON): Mallard reports errors of a campaign file as text on stderr
    (`mallard campaign COMMAND: FILE: axis[0].range: must be [low, high], two numbers`); their place is parsed
    from it."""

    text: str
    section: str = ""
    key: str = ""


WHERE = re.compile(r"^(?P<table>[a-z_]+)(?:\[(?P<i>\d+)\])?(?:\.(?P<key>[A-Za-z_][\w-]*))?")
TABLES = ("axis", "qoi", "design", "run", "continuation")


def _place(where: str) -> tuple[str, str] | None:
    """`axis[0].range` -> ("axis:0", "range"); `run.launcher` -> ("run", "launcher"); `base` -> ("general", "base")."""
    m = WHERE.fullmatch(where)
    if m is None:
        return None
    table, i, key = m.group("table"), m.group("i"), m.group("key") or ""
    if table in ("axis", "qoi") and i is not None:
        return f"{table}:{i}", key
    if table in TABLES and i is None:
        return table, key
    if i is None and not key and table in (k.key for k in GENERAL):
        return "general", table
    return None


def parse_problem(stderr: str, path: Path | None = None) -> Problem:
    """Mallard's message without its command and file, with the section and key it names."""
    lines = [ln for ln in stderr.strip().splitlines() if ln.strip()]
    text = lines[-1].strip() if lines else "mallard campaign failed"
    text = re.sub(r"^mallard campaign \w+: ", "", text)
    if path is not None:
        for p in {str(path), os.path.realpath(path), str(path.resolve())}:
            text = text.replace(f"{p}: ", "")
    head, sep, rest = text.partition(": ")
    placed = _place(head) if sep else None
    if placed:
        return Problem(rest, *placed)
    m = re.match(r"^(\S+) is required$", text)
    if m and (placed := _place(m.group(1))):
        return Problem("required", *placed)
    m = re.match(r"^unknown keys? (\S+?)(?:,|$)", text)
    if m:
        where = m.group(1)
        parent, _, key = where.rpartition(".")
        placed = _place(parent) if parent else ("general", "")
        return Problem(text, placed[0] if placed else "", key if placed else "")
    m = re.match(r"^axis '([^']+)': ", text)
    if m:
        return Problem(text.partition(": ")[2], f"axis-name:{m.group(1)}")
    m = re.match(r"^point \S+: key '([^']+)': ", text)
    if m:
        return Problem(text, f"set-key:{m.group(1)}", "set")
    if text == "no [[axis]]" or text.startswith("two axes named"):
        return Problem(text, "axes")
    if text.startswith(("give base", "the base input", "links:")):
        return Problem(text, "general", "links" if text.startswith("links") else "base")
    if text.startswith("a ") and " design needs an axis with a range" in text:
        return Problem(text, "design", "type")
    return Problem(text)


def section_of(problem: Problem, axes: Sequence[dict[str, Any]]) -> Problem:
    """An error placed by an axis's name (`axis 'Re': ...`) or by a solver key of a `set` placed at the axis."""
    kind, _, name = problem.section.partition(":")
    if kind == "axis-name":
        index = next((i for i, a in enumerate(axes) if a.get("name") == name), None)
        key = "n" if "needs n" in problem.text else "range" if "range" in problem.text else ""
        return Problem(problem.text, f"axis:{index}" if index is not None else "axes", key if index is not None else "")
    if kind == "set-key":
        index = next((i for i, a in enumerate(axes) if name in (a.get("set") or {})), None)
        return Problem(
            problem.text, f"axis:{index}" if index is not None else "axes", "set" if index is not None else ""
        )
    return problem


def point_values(directory: Path) -> dict[str, Any]:
    """The point's record written by `plan` (`point.json`): its values, settings and continuation source."""
    try:
        data = json.loads((directory / POINT_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def t_stop(directory: Path) -> float | None:
    try:
        data = tomllib.loads((directory / "input.toml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError):
        return None
    v = (data.get("run") or {}).get("t_stop")
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) and v > 0 else None


def point_rows(status: dict[str, Any] | None, plan: dict[str, Any] | None, axes: Sequence[str]) -> list[dict[str, Any]]:
    """The points table: status's rows (every point of the campaign as it stands), each with its axis values from
    the plan or its `point.json`, and how far its run is."""
    planned = {p["name"]: p for p in (plan or {}).get("points", [])}
    rows = []
    for r in (status or {}).get("points", []):
        directory = Path(r["directory"])
        p = planned.get(r["name"]) or point_values(directory)
        values = p.get("values") or {}
        t, stop = r.get("t"), t_stop(directory) if r.get("t") is not None else None
        progress = 100.0 if r["status"] == "done" else min(100.0, 100.0 * t / stop) if t is not None and stop else 0.0
        rows.append(
            {
                "name": r["name"],
                "directory": r["directory"],
                "status": r["status"],
                "values": [_short(values[a]) if a in values else "" for a in axes],
                "planned": bool(values),
                "attempts": r.get("attempts") or 0,
                "step": "" if r.get("step") is None else str(r["step"]),
                "t": "" if t is None else _short(float(t)),
                "wall": "" if r.get("wall") is None else f"{float(r['wall']):.1f}",
                "outcome": r.get("outcome") or "",
                "reason": r.get("reason") or "",
                "job": r.get("job") or "",
                "progress": round(progress, 1),
                "continued": ((p.get("continued") or {}).get("from") or ""),
                "settings": [
                    {"k": k, "v": _short(v) if isinstance(v, float) else display_value(v)}
                    for k, v in (p.get("settings") or {}).items()
                ],
            }
        )
    return rows


def counts(rows: Sequence[dict[str, Any]]) -> dict[str, int]:
    out = dict.fromkeys(("done", "running", "pending", "failed", "waiting"), 0)
    for r in rows:
        out[r["status"]] = out.get(r["status"], 0) + 1
    return out


# Results


def _number(v: Any) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return float(v) if math.isfinite(v) else None


def results_table(data: dict[str, Any], axes: Sequence[str], qois: Sequence[str]) -> dict[str, Any]:
    """`results`' rows as the table shows them: point, axes, status, each QoI with its interval."""
    cols = ["point", *axes, "status"]
    for q in qois:
        cols.append(q)
    rows = []
    for r in data.get("rows", []):
        cells = [str(r.get("point", "")), *(_cell(r.get(a)) for a in axes), str(r.get("status", ""))]
        for q in qois:
            v, ci = r.get(q), r.get(f"{q}_ci")
            cells.append(_cell(v) + (f" ± {float(ci):.2g}" if _number(ci) is not None else ""))
        rows.append({"cells": cells, "status": r.get("status", ""), "name": r.get("point", "")})
    return {"columns": cols, "rows": rows, "file": data.get("file", "")}


def _cell(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.6g}"
    return str(v)


@dataclass
class Series:
    curves: list[Curve] = field(default_factory=list)
    errors: list[list[float]] = field(default_factory=list)
    scatter: bool = False


def results_series(
    data: dict[str, Any], x: str, qoi: str, group: str = "", sampled: bool = False, log_x: bool = False
) -> Series:
    """One QoI over one axis: a curve per value of `group` (another axis), points sorted along x, with each mean's
    95% interval; a sampled design's points scattered."""
    by: dict[str, list[tuple[float, float, float]]] = {}
    for r in data.get("rows", []):
        xv, yv = _number(r.get(x)), _number(r.get(qoi))
        if xv is None or yv is None:
            continue
        label = f"{group} = {_cell(r.get(group))}" if group else qoi
        by.setdefault(label, []).append((xv, yv, _number(r.get(f"{qoi}_ci")) or 0.0))
    out = Series(scatter=sampled)
    for label, pts in sorted(by.items(), key=lambda kv: _sort_key(kv[0])):
        pts.sort()
        out.curves.append(Curve(label, [p[0] for p in pts], [p[1] for p in pts]))
        out.errors.append([p[2] for p in pts])
    return out


def _sort_key(label: str) -> tuple[float, str]:
    v = label.rpartition(" = ")[2]
    try:
        return (float(v), label)
    except ValueError:
        return (math.inf, label)


def log_spaced(axis: dict[str, Any]) -> bool:
    return axis.get("spacing") == "log"


# Convergence


def convergence_rows(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Each group of `convergence`, with its quantities' finest and extrapolated values, observed order, GCI,
    behavior and verdict."""
    out = []
    for g in data.get("groups", []):
        quantities = []
        for q in g.get("quantities") or []:
            e = q.get("estimate") or {}
            values = q.get("values") or []
            gci = _number(e.get("gci"))
            quantities.append(
                {
                    "name": q.get("name", ""),
                    "finest": _cell(values[-1]) if values else "",
                    "extrapolated": _cell(e.get("extrapolated")),
                    "order": "" if _number(e.get("order")) is None else f"{e['order']:.3g}",
                    "gci": "" if gci is None else f"{100 * gci:.3g}%",
                    "behavior": q.get("behavior", ""),
                    "status": q.get("status", ""),
                    "verdict": q.get("verdict", ""),
                }
            )
        out.append(
            {
                "label": g.get("label", ""),
                "group": ", ".join(f"{k} = {_cell(v)}" for k, v in (g.get("group") or {}).items()) or "all points",
                "points": g.get("points", []),
                "sizes": ", ".join(_cell(s) for s in g.get("sizes", [])),
                "status": g.get("status", ""),
                "error": g.get("error") or "",
                "notes": g.get("notes") or [],
                "quantities": quantities,
            }
        )
    return out


def convergence_series(data: dict[str, Any], label: str, quantity: str) -> tuple[list[Curve], list[bool]]:
    """A quantity of a group over the refinement axis's sizes, and its extrapolated value at size zero."""
    g = next((g for g in data.get("groups", []) if g.get("label") == label), None)
    if g is None:
        return [], []
    q = next((q for q in g.get("quantities") or [] if q.get("name") == quantity), None)
    if q is None:
        return [], []
    sizes = [float(s) for s in g.get("sizes", [])]
    values = [_number(v) for v in q.get("values") or []]
    pts = [(s, v) for s, v in zip(sizes, values, strict=False) if v is not None]
    curves = [Curve(quantity, [p[0] for p in pts], [p[1] for p in pts])]
    markers = [False]
    ext = _number((q.get("estimate") or {}).get("extrapolated"))
    if ext is not None:
        curves.append(Curve("extrapolated", [0.0], [ext]))
        markers.append(True)
    return curves, markers


# The driver


class Driver:
    """`mallard campaign run` working in the background: its progress lines (stderr) kept as they come, its final
    status (stdout, JSON) once it exits. The points it started keep running if it stops: `run` again follows
    them."""

    def __init__(self, proc: subprocess.Popen[str], argv: Sequence[str]) -> None:
        self.proc = proc
        self.argv = list(argv)
        self.lines: list[str] = []
        self.stdout = ""
        self._lock = threading.Lock()
        self._threads = [
            threading.Thread(target=self._read_err, daemon=True),
            threading.Thread(target=self._read_out, daemon=True),
        ]
        for t in self._threads:
            t.start()

    def _read_err(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            with self._lock:
                self.lines.append(line.rstrip("\n"))

    def _read_out(self) -> None:
        assert self.proc.stdout is not None
        text = self.proc.stdout.read()
        with self._lock:
            self.stdout = text

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    @property
    def returncode(self) -> int | None:
        return self.proc.poll()

    def log(self) -> list[str]:
        with self._lock:
            return list(self.lines)

    def result(self) -> dict[str, Any] | None:
        for t in self._threads:
            t.join(timeout=1)
        try:
            data = json.loads(self.stdout)
        except ValueError:
            return None
        return data if isinstance(data, dict) else None

    def stop(self) -> None:
        """Stop the driver alone (its points run on)."""
        if self.running:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


def run_args(
    only: Sequence[str] = (), retry: bool = False, concurrency: int | None = None, force: bool = False
) -> list[str]:
    """The options of `mallard campaign run` for what the page asks."""
    args: list[str] = []
    for pattern in only:
        args += ["--only", pattern]
    if retry:
        args.append("--retry")
    if concurrency:
        args += ["--concurrency", str(concurrency)]
    if force:
        args.append("--force")
    return args

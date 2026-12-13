"""Campaigns: one case run at many points of a parameter space, declared in a campaign file and driven by
`mallard campaign` (plan, run, status, results, convergence), whose JSON is all the GUI knows of a campaign.

The file is edited as a document (tomlkit), so comments and layout survive. Its form is Mallard's catalog of
campaign keys (`mallard campaign keys --format json`), errors come placed at their key (`mallard-campaign-error`),
the points with their values before they run (`plan --dry-run`, `status`) and a run's progress as events
(`run --format jsonl`). A Mallard without `mallard campaign keys` has none of these: the page says so.
"""

from __future__ import annotations

import json
import math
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
KEYS_SCHEMA = "mallard-campaign-keys"
SECTION_OF = {"": "general"}  # the catalog's section of the top level, as the tree names it


@dataclass(frozen=True)
class Key:
    """A key of the campaign file as the catalog has it: its form control (`text`, `number`, `integer`, `bool`,
    `select`, `array`, `pairs` for a table of names and values, `value` for a number or an expression), what
    leaving it out means, and when it applies."""

    key: str
    kind: str
    help: str
    default: str = ""
    choices: tuple[str, ...] = ()
    required: bool = False
    one_of: tuple[str, ...] = ()
    applies: tuple[tuple[str, Any], ...] = ()
    when: str = ""


def _plain(markdown: str) -> str:
    """A catalog description without its Markdown: link text kept, code marks dropped."""
    return re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", markdown).replace("`", "")


def _shown_default(entry: dict[str, Any]) -> str:
    def bare(toml: str) -> str:
        return toml[1:-1] if len(toml) > 1 and toml[0] == toml[-1] == '"' else toml

    if "default" in entry:
        return bare(entry["default"])
    by = entry.get("default_by")
    if by:
        grouped: dict[str, list[str]] = {}
        for value, d in by["defaults"].items():
            grouped.setdefault(bare(d), []).append(value)
        return ", ".join(f"{d} ({', '.join(v)})" for d, v in grouped.items())
    return _plain(entry.get("unset", ""))


def _kind(entry: dict[str, Any]) -> str:
    if entry.get("form") == "named":
        return "pairs"
    if entry.get("values"):
        return "select"
    return {"string": "text", "number|string": "value"}.get(entry["type"], str(entry["type"]))


@dataclass
class Catalog:
    """Mallard's catalog of campaign keys: each section's keys in order (`general` the top level), and each
    section's place in the guide."""

    sections: dict[str, tuple[Key, ...]]
    anchors: dict[str, str]

    @classmethod
    def from_json(cls, data: dict[str, Any]) -> Catalog:
        sections: dict[str, list[Key]] = {"general": []}
        anchors: dict[str, str] = {}
        for path, e in data["keys"].items():
            section = SECTION_OF.get(e["section"], e["section"])
            if e.get("form") in ("table", "array"):
                sections.setdefault(SECTION_OF.get(path, path), [])
                anchors[SECTION_OF.get(path, path)] = e.get("docs", "").partition("#")[2]
                continue
            anchors.setdefault(section, e.get("docs", "").partition("#")[2])
            sections.setdefault(section, []).append(
                Key(
                    path.rpartition(".")[2],
                    _kind(e),
                    _plain(e.get("description", "")),
                    _shown_default(e),
                    tuple(e.get("values") or ()),
                    bool(e.get("required")),
                    tuple(e.get("one_of") or ()),
                    tuple((e.get("applies") or {}).items()),
                    e.get("when", ""),
                )
            )
        return cls({k: tuple(v) for k, v in sections.items()}, anchors)

    def key(self, section: str, key: str) -> Key | None:
        return next((k for k in self.sections.get(section.split(":")[0], ()) if k.key == key), None)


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

    def __init__(self, path: Path, catalog: Catalog) -> None:
        self.path = path
        self.catalog = catalog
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
        spec = self.catalog.key(section, key)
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
        t = self.table(section)
        data = self.data
        out = []
        for k in self.catalog.sections.get(name, ()):
            raw = None if t is None or k.key not in t else _unwrap(t[k.key])
            why = _why_not(self.catalog, name, k, raw, t, data)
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


def _current(catalog: Catalog, path: str, name: str, t: Any, data: dict[str, Any]) -> Any:
    """The value of the key at `path` (`axis.range`, `run.launcher`) as the file sets it, else its default: in
    this entry for a key of the same section, else in its own table."""
    section, _, key = path.rpartition(".")
    table = t if SECTION_OF.get(section, section) == name else data if not section else data.get(section)
    if isinstance(table, list):
        table = None
    value = None if table is None or key not in table else _unwrap(table[key])
    if value is None and (k := catalog.key(SECTION_OF.get(section, section), key)) is not None and k.default:
        return k.default
    return value


def _why_not(catalog: Catalog, name: str, k: Key, raw: Any, t: Any, data: dict[str, Any]) -> str:
    """Why a key does not apply ("" if it does), from the catalog's `one_of` and `applies`; "hidden" for a key
    left out that only goes with another key that is not set, or whose alternative is set."""
    own = k.key if name == "general" else f"{name}.{k.key}"
    if raw is None and any(o != own and _current(catalog, o, name, t, data) is not None for o in k.one_of):
        return "hidden"
    for path, allowed in k.applies:
        value = _current(catalog, path, name, t, data)
        if allowed is True:
            if value is None:
                return "hidden" if raw is None else f"applies when {path} is set"
        elif value not in allowed:
            return f"applies when {k.when}" if k.when else f"applies when {path} is {' or '.join(allowed)}"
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
    """An error of the campaign file as Mallard reports it (`mallard-campaign-error`), at the node of the tree
    (`axis:0`, `run`, `general`) and the key of its form it names."""

    text: str
    section: str = ""
    key: str = ""
    line: int | None = None


TREE = {"": "general", "axis": "axes", "qoi": "qois"}


def place(section: str | None, key: str | None) -> tuple[str, str]:
    """Mallard's table and key as the tree's node and the form's key: `axis[0]`, `range` -> (`axis:0`, `range`);
    an entry of `axis[0].set` -> (`axis:0`, `set`); `""`, `base` -> (`general`, `base`)."""
    if section is None:
        return "", ""
    table, _, sub = section.partition(".")
    m = re.fullmatch(r"(\w+)\[(\d+)\]", table)
    node = f"{m.group(1)}:{m.group(2)}" if m else TREE.get(table, table)
    return node, sub or key or ""


def problems(error: dict[str, Any]) -> list[Problem]:
    """Each error of a `mallard-campaign-error` answer, placed."""
    out = []
    for e in error.get("errors") or []:
        section, key = place(e.get("section"), e.get("key"))
        sub = (e.get("section") or "").partition(".")[2]
        text = f"{e.get('key')}: {e.get('message')}" if sub and e.get("key") else str(e.get("message") or "")
        out.append(Problem(text, section, key, e.get("line")))
    return out or [Problem("mallard campaign failed")]


def point_rows(
    status: dict[str, Any] | None,
    plan: dict[str, Any] | None,
    axes: Sequence[str],
    live: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """The points table: the plan's points (`plan --dry-run` of the campaign as it stands), each with its state
    from status (pending if status has none), else status's rows alone; with its axis values, solver keys and the
    t_stop it runs to, and a running point's newest progress from the driver's events."""
    planned = {p["name"]: p for p in (plan or {}).get("points", [])}
    states = {r["name"]: r for r in (status or {}).get("points", [])}
    source = [
        states.get(name) or {"name": name, "directory": p["directory"], "status": "pending"}
        for name, p in planned.items()
    ] or list(states.values())
    rows = []
    for r in source:
        p = planned.get(r["name"], {})
        values = r.get("values") or p.get("values") or {}
        stop = r.get("t_stop") if "t_stop" in r else p.get("t_stop")
        step, t, wall = r.get("step"), r.get("t"), r.get("wall")
        e = (live or {}).get(r["name"])
        if e is not None and r["status"] == "running" and (step is None or (e.get("step") or 0) > step):
            step, t, wall = e.get("step"), e.get("t"), e.get("wall")
        progress = 100.0 if r["status"] == "done" else min(100.0, 100.0 * t / stop) if t is not None and stop else 0.0
        rows.append(
            {
                "name": r["name"],
                "directory": r["directory"],
                "status": r["status"],
                "values": [_short(values[a]) if a in values else "" for a in axes],
                "attempts": r.get("attempts") or 0,
                "step": "" if step is None else str(step),
                "t": "" if t is None else _short(float(t)),
                "t_stop": "" if stop is None else _short(float(stop)),
                "wall": "" if wall is None else f"{float(wall):.1f}",
                "outcome": r.get("outcome") or "",
                "reason": r.get("reason") or "",
                "job": r.get("job") or "",
                "progress": round(progress, 1),
                "continued": r.get("continue_from") or p.get("continue_from") or "",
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


def event_text(e: dict[str, Any]) -> str | None:
    """The line Mallard's text mode prints for an event of `run --format jsonl` (none for progress)."""
    kind, name = e.get("type"), e.get("point")
    if kind == "started":
        return f"started  {name} (attempt {e.get('attempt')}" + (f", from {e['restart']})" if e.get("restart") else ")")
    if kind == "finished":
        return f"finished {name}"
    if kind == "failed":
        if e.get("error"):
            return f"failed   {name}: {e['error']}"
        return f"failed   {name}: {e.get('outcome') or 'no end record'}" + (
            f" ({e['reason']})" if e.get("reason") else ""
        )
    if kind == "skipped":
        return f"skipped  {name}: {e.get('reason')}"
    if kind == "waiting":
        return f"waiting  {name}"
    if kind == "error":
        return "; ".join(p.text for p in problems(e))
    return None


class Driver:
    """`mallard campaign run --format jsonl` working in the background: its events kept as they come (a point
    started, its progress, finished or failed), the last its final status or its error. The points it started
    keep running if it stops: `run` again follows them."""

    def __init__(self, proc: subprocess.Popen[str], argv: Sequence[str]) -> None:
        self.proc = proc
        self.argv = list(argv)
        self.events: list[dict[str, Any]] = []
        self.progress: dict[str, dict[str, Any]] = {}
        self.stderr: list[str] = []
        self._lock = threading.Lock()
        self._threads = [
            threading.Thread(target=self._read_out, daemon=True),
            threading.Thread(target=self._read_err, daemon=True),
        ]
        for t in self._threads:
            t.start()

    def _read_out(self) -> None:
        assert self.proc.stdout is not None
        for line in self.proc.stdout:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not isinstance(e, dict):
                continue
            with self._lock:
                if e.get("type") == "progress":
                    self.progress[str(e.get("point"))] = e
                else:
                    self.events.append(e)

    def _read_err(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            with self._lock:
                self.stderr.append(line.rstrip("\n"))

    @property
    def running(self) -> bool:
        return self.proc.poll() is None

    @property
    def returncode(self) -> int | None:
        return self.proc.poll()

    def log(self) -> list[str]:
        """The driver's lines, as Mallard's text mode prints them, and anything it printed on stderr."""
        with self._lock:
            lines = [t for e in self.events if (t := event_text(e))]
            return lines + list(self.stderr)

    def live(self) -> dict[str, dict[str, Any]]:
        """The newest progress event of each point."""
        with self._lock:
            return dict(self.progress)

    def _last(self, kind: str) -> dict[str, Any] | None:
        for t in self._threads:
            t.join(timeout=1)
        with self._lock:
            return next((e for e in reversed(self.events) if e.get("type") == kind), None)

    def result(self) -> dict[str, Any] | None:
        """The final status (`mallard-campaign-status`'s members), once the driver is done."""
        done = self._last("done")
        return None if done is None else {k: v for k, v in done.items() if k not in ("type", "exit_status")}

    def error(self) -> dict[str, Any] | None:
        """The error that stopped the driver (`mallard-campaign-error`'s members), if one did."""
        return self._last("error")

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

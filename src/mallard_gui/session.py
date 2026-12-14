"""One user's session: the project, the open case, its catalog and check, and its runs.

This is the GUI's logic without the UI: the trame app binds it to widgets, the tests drive it directly.
"""

from __future__ import annotations

import json
import re
import tempfile
import threading
import tomllib
from collections.abc import Callable, Container, Iterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import tomlkit

from . import choices, recent, typed, unit_keys, units
from .backends.base import Backend, Job, JobState, RunSpec
from .backends.k8s import HelperPod
from .backends.local import LocalBackend
from .backends.ssh import RemoteError
from .backends.staging import run_input
from .checkinfo import LaunchOptions
from .checklinks import referenced_keys
from .data.chunks import tree_at
from .data.locations import LOCAL, ShellLocation, SshLocation, TransferError
from .data.manager import DataManager
from .data.relocate import RelocateError, Relocator, RestartCheck, location_exec, mallard_command
from .executables import Executables
from .features import FEATURES, has_content, is_on, missing_mechanism
from .fields import FieldCatalog, Where, toml_array
from .grouping import grouped
from .input_doc import InputDocument, display_value, format_path, parse_path, parse_value
from .live import CONTROL_FILE_INTERVAL
from .mallard import (
    EXPRESSIONS_GUIDE,
    CheckReport,
    ControlReply,
    Diagnostic,
    KeyInfo,
    Mallard,
    MallardError,
    Species,
    Superseded,
    bare_literal,
    catalog_html,
    catalog_text,
    first_sentence,
    read_catalog,
    site_url,
    table_summary,
)
from .postjobs import Launcher, LocalLauncher, PostJobs, SlurmLauncher
from .presets import PresetView, SetupError, line_signature, run_log_presets, switch_changes
from .presets import compute as compute_presets
from .project import Project, RunRecord, copy_project_files, sha256_file
from .runlog import RunLogFollower, RunState
from .setup import regions as setup_regions
from .setup.editor import COORDINATE_KEYS, canonical
from .signal_analysis import Analyzer
from .throughput import TIME_CAP, Summary, Throughput, from_runs, from_table, interval_for
from .throughput import measure as measure_throughput
from .units import Dim, UnitError, convert, dimension_of, field_of, parse_unit, si_unit, store
from .vectors import SHAPED, component, point_list_of, vector_of
from .view.scene import label_of
from .viewer.batch import BatchImages
from .viewer.client import LocalViewer, RemoteViewer, StdioViewer, Viewer, start_remote_viewer
from .viewer.engine import ViewerError
from .viewer.k8s import K8sViewer, SocketViewer
from .viewer.parallel import (
    DRIVER_DIR,
    LocalParallelViewer,
    ParallelPlan,
    plan,
    start_parallel_viewer,
)

# The case tree's order, as a case is built, under the headings of Mallard's input reference (docs/input.md) and
# user guide: group, then its sections (id, title, the tables each shows). Presentation only.
# TODO(#1256): order and grouping as display hints of the catalog.
GROUPS: tuple[tuple[str, tuple[tuple[str, str, tuple[str, ...]], ...]], ...] = (
    ("Geometry", (("mesh", "Mesh", ("mesh",)), ("periodic", "Periodicity", ("periodic",)))),
    (
        "Physics",
        (
            ("physics", "Physics", ("physics",)),
            ("chemistry", "Chemistry", ("chemistry",)),
            ("les", "LES", ("les",)),
            ("radiation", "Radiation", ("radiation",)),
            ("particles", "Particles", ("particles",)),
        ),
    ),
    (
        "Conditions",
        (
            ("initialize", "Initial state", ("initialize",)),
            ("boundaries", "Boundaries", ("boundaries",)),
            ("regions", "Regions", ("regions",)),
            ("sponges", "Sponges", ("sponges",)),
            ("sources", "Sources", ("source", "sources")),
        ),
    ),
    ("Solver", (("numerics", "Numerics", ("numerics",)), ("run", "Run", ("run",)))),
    (
        "Output",
        (
            ("output", "Output", ("output", "write_data", "forces", "integrals")),
            ("probes", "Probes", ("probes",)),
            ("statistics", "Statistics", ("statistics",)),
            ("triggers", "Triggers", ("triggers",)),
        ),
    ),
    ("Execution", (("parallel", "Parallel", ("parallel",)),)),
)
SECTIONS: tuple[tuple[str, str, tuple[str, ...]], ...] = tuple(sec for _, secs in GROUPS for sec in secs)
# Shown whether or not the catalog lists them; the other sections only when a catalog or the input has them.
CORE_SECTIONS = {
    "mesh",
    "physics",
    "boundaries",
    "initialize",
    "numerics",
    "regions",
    "probes",
    "output",
    "statistics",
    "run",
}
# `[check]` holds the check's own test settings, not the case's: the check is reported in the check status.
NOT_SECTIONS = {"check"}
OTHER_GROUP = "Other"
_KNOWN_TABLES = {t for _, _, tables in SECTIONS for t in tables}


# Keys a table leads with: which entry it is and what kind or model, on which its other keys depend.
LEAD = ("name", "type", "model")


def catalog_path(path: str) -> str:
    """`boundaries[1].T` and `boundaries[name = "x"].T` -> `boundaries.T`, as the catalog names keys."""
    return ".".join(s for s in parse_path(path) if isinstance(s, str))


def region_form(key: str, described: Container[str]) -> str:
    """A key of an inline region (`write_data.region.center`, `probes.region.regions.size`) as `[regions]` names
    it, where `described` has only that form: a region takes the same keys wherever it is written."""
    if key in described:
        return key
    segments = key.split(".")
    for i in range(len(segments) - 2, 0, -1):
        if segments[i] == "region" or (segments[i] == "regions" and segments[i - 1] == "region"):
            return ".".join(["regions", "<name>", *segments[i + 1 :]])
    return key


@dataclass
class Row:
    path: str
    label: str
    value: str
    set: bool
    type: str | None = None
    widget: str = "text"
    unit: str = ""
    options: list[str] = field(default_factory=list)
    placeholder: str = ""
    required: bool = False
    missing: str = ""  # a required key the input leaves unset: what it needs, in plain words
    error: str = ""
    severity: str = ""
    readonly: bool = False
    number: str = ""  # a dimensional key's number, shown beside its unit selector
    unit_choice: str = ""
    unit_options: list[str] = field(default_factory=list)
    origin: str = ""  # "preset" (a preset fills it) or "override" (the input sets it over the preset)
    other_dim: str = ""  # "3D only" for a key the case's dimension does not read
    unread: str = ""  # why this case does not read a key of a table it reads (`unread_reason`)
    unset: str = ""  # "not set" (": no wall-clock limit"): an unset key with no default value
    help: dict[str, Any] = field(default_factory=dict)  # the key's catalog entry, for the key help
    entry: str = ""  # a link row's array entry (`sponges[1]`), which it can duplicate and delete
    free: bool = False  # its dropdown also takes a value not listed (names the check may not know yet)
    new: str = ""  # its dropdown ends with "New…", which makes one of these ("regions") and names it
    option_notes: dict[str, str] = field(default_factory=dict)  # option -> what it is, in one line
    more: bool = False  # one of its entry's other options, behind "More options" (`Session._more_options`)
    reference: str = ""  # it names something the case view draws ("regions", "zones"): its options preview it
    file: bool = False  # it names a file, chosen with the file dialog
    comp: dict[str, Any] = field(default_factory=dict)  # a composition's editor: basis, entries, sum, species
    fields: list[dict[str, str]] = field(default_factory=list)  # a field list's entries: problem, names covered
    oneof: dict[str, Any] = field(default_factory=dict)  # alternatives' selector: labels, active, conflict, clear
    vector: dict[str, Any] = field(default_factory=dict)  # one box per component: labels, values, placeholders
    unit_unknown: str = ""  # why the key's unit is not known from the key alone (`unit_keys.UNKNOWN`)
    points: dict[str, Any] = field(default_factory=dict)  # a list of points: labels, and rows of components
    models: dict[str, dict[str, str]] = field(default_factory=dict)  # value -> its theory page: url, tip, cite
    expression: dict[str, Any] = field(default_factory=dict)  # it takes an expression: variables, what of, guide
    notes: dict[str, dict[str, str]] = field(default_factory=dict)  # value -> what it does: summary, cost, why
    checks: list[dict[str, Any]] = field(default_factory=list)  # a set of choices' boxes: value, on, unknown
    table: dict[str, Any] = field(default_factory=dict)  # the flamelet table it names, read by Mallard (`table_info`)

    def to_dict(self) -> dict[str, Any]:
        return dict(vars(self))


def meets(entry: dict[str, Any], key: str, value: str) -> bool:
    """Whether an entry sets key, or with value, sets it to value or to a list that holds it (a catalog `with`)."""
    if not value:
        return key in entry
    given = entry.get(key)
    return given == value or (isinstance(given, list) and value in given)


def strings(value: Any) -> Iterator[str]:
    """Every string in a value, through its tables and arrays."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from strings(v)


@dataclass
class Group:
    title: str
    rows: list[Row]
    note: str = ""
    collapsed: bool = False
    id: str = ""  # the table's path, else the title
    depth: int = 0  # nesting under the selected table
    entry: str = ""  # an array entry the group shows (`initialize.regions[0]`), which it can duplicate and delete
    add: dict[str, Any] = field(default_factory=dict)  # the array or named table it adds entries to: path, types
    feature: dict[str, Any] = field(default_factory=dict)  # an optional feature's switch (features.py)
    models: dict[str, Any] = field(default_factory=dict)  # the gas models to choose from (`mallard list models`)
    hidden: bool = False  # under a feature that is off
    help: dict[str, Any] = field(default_factory=dict)  # the table's catalog text, where it has some
    empty: str = ""  # what an array with no entries says, where the generic words say too little
    error: str = ""  # a diagnostic of the table itself (`[les.combustion] needs a reacting ...`)
    severity: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "note": self.note,
            "collapsed": self.collapsed,
            "id": self.id or self.title,
            "depth": self.depth,
            "entry": self.entry,
            "add": self.add,
            "feature": self.feature,
            "models": self.models,
            "hidden": self.hidden,
            "help": self.help,
            "empty": self.empty,
            "error": self.error,
            "severity": self.severity,
            "rows": [r.to_dict() for r in self.rows],
            "more": sum(r.more for r in self.rows),  # how many of its rows are behind "More options"
        }


RESUMABLE = ("stopped", "signal", "wall_time_limit")
# What Add calls an entry, in plain words, and a one-line description for a catalog with none (or only a long
# one), worded after the catalog's (`mallard list keys`).
ENTRY_KINDS: dict[str, tuple[str, str]] = {
    "write_data": ("Field snapshots", "Snapshots of the solution and restart files"),
    "forces": ("Forces on a boundary", "Write the force of the fluid on a boundary zone to a CSV file"),
    "probes": ("Probe", "Samples of the solution on a geometry, or reductions over a region"),
    "triggers": ("Trigger", "A condition on the run and what to do once it holds"),
    "sponges": ("Sponge layer", "Relaxes the solution toward a reference state"),
    "sources": ("Source term", "Source terms per unit volume"),
    "boundaries": ("Boundary condition", "The condition on a boundary zone"),
    "boundaries.data": ("Table", "A CSV table whose columns this entry's expressions can use"),
    "initialize.data": ("Table", "A CSV table whose columns the initial state's expressions can use"),
    "initialize.regions": ("Region state", "A state layered over the base state inside a region"),
    "periodic": ("Periodic pair", "Pairs two boundary zones into a periodic seam"),
    "regions": ("Region", "A named region any region key can give by its name"),
    "mesh.curved": ("Curved boundary", "Projects a boundary zone onto the surface of a region"),
    "particles.injectors": ("Particle injector", "Particles seeded at a point, on boundary zones or in a region"),
    "particles.walls": ("Particle walls", "How particles interact with walls and symmetry planes"),
    "particles.probes": ("Particle probe", "Statistics of particle expressions over the particles in a region"),
    "particles.quantities": ("Particle quantity", "A value each particle follows along its path"),
    "particles.trajectories": ("Particle trajectories", "A subset of the particles, written along their paths"),
    "particles.crossings": ("Particle crossings", "Particles leaving through a boundary zone or crossing a surface"),
    "particles.fluxes": ("Particle fluxes", "The particles crossing a surface, counted per interval"),
    "statistics.conditional": ("Conditional statistics", "PDFs of a variable and the conditional means of fields"),
}
ONE_LINE = 80  # characters: a catalog description's first sentence longer than this gives way to ENTRY_KINDS'
# A new entry's values for keys it must set, where Mallard's own messages suggest them: `mallard check` on an
# entry without `fields` says 'Add fields = ["RHO", "U", "P"]'; one of `interval` or `time_interval` is needed.
NEW_ENTRY_VALUES: dict[str, dict[str, Any]] = {"write_data": {"fields": ["RHO", "U", "P"], "interval": 100}}
# What a required key the input leaves unset needs, in plain words (others: REQUIRED_NOTE).
REQUIRED_NOTES = {
    "write_data.fields": "Choose at least one field to save",
    "forces.zone": "Choose the boundary zone to measure",
    "triggers.when": "Write the condition, e.g. t > 0.5",
    "triggers.do": "Choose what to do once the condition holds",
    "probes.fields": "Choose at least one field to sample",
}
REQUIRED_NOTE = "Required: the case can't run until this is set"
# Descriptions that say which values of the table's `type` read a key (Mallard's `for_types` only says where a key
# is known to apply, so these still decide where it does not), "(`line`, or without `type`) ...", or that it is an
# alternative to another key, "Instead of `type`: ...", "Instead of, or with, `boundary`: ...".
FOR_VALUES = re.compile(r"^\((?P<list>(?:`[^`]+`|,|\s|or|and|without)+)\)")
INSTEAD_OF = re.compile(r"^Instead of(?:, or with,)? (?:`(?P<key>[^`]+)`|a (?P<word>type)\b)")
WHEN_TYPE = re.compile(r'^type = (?P<list>"[^"]+"(?:(?:, | or )"[^"]+")*)$')
WHEN_READS = re.compile(r"^(?:\dD, and )?an expression of the entry reads (?P<list>\w+(?: or \w+)*)$")
# FALLBACK, until Mallard's catalog marks the keys an entry is about (it has no `advanced` or `essential` flag): an
# entry's keys shown before "More options", beside those it requires, sets or reads by its type (`essential`).
ESSENTIAL_FALLBACK: dict[str, frozenset[str]] = {
    "probes": frozenset({"fields", "interval", "time_interval", "region", "boundary"}),
    "write_data": frozenset({"fields", "interval", "time_interval", "format", "region", "regions"}),
    "forces": frozenset({"zone", "interval", "file"}),
    "sponges": frozenset({"region", "strength"}),
    "sources": frozenset({"region"}),
    "statistics.conditional": frozenset({"fields", "variable", "bins", "range"}),
}
MORE_AT_LEAST = 3  # options behind "More options" only when they are this many; fewer stay in the list
# FALLBACK for catalogs without `with` (before Mallard #1843), and for n_points and the circle keys, which their
# `for_types` cannot rule out: read only with some values
# of the table, as `src/solver/probes.cpp` reads them. Each is (key, predicate on the entry, why not).
APPLIES_FALLBACK: dict[str, tuple[Callable[[dict[str, Any]], bool], str]] = {
    "probes.n_points": (
        lambda e: "region" in e or e.get("type") not in ("point", "points", None),
        "a point probe has one sample",
    ),
    "probes.copies": (lambda e: "region" in e, "only a probe over a region has copies"),
    "probes.moment_center": (lambda e: "moment" in (e.get("reductions") or []), "read with the moment reduction"),
    "probes.pivot": (lambda e: "rotate" in e or "scale" in e, "the center of rotate and scale"),
    # Mallard 0.10's catalog lists the circle and arc keys among every probe's, undescribed
    "probes.center": (lambda e: e.get("type") in ("circle", "arc"), "read by circle and arc probes"),
    "probes.radius": (lambda e: e.get("type") in ("circle", "arc"), "read by circle and arc probes"),
    "probes.angles": (lambda e: e.get("type") == "arc", "read by arc probes"),
}
LISTED = ("regions", "zones", "species")  # names a key may list, each a box to check
LOCAL_COORDINATE_KEYS = ("walls", "corners")  # read with origin and toward, by expressions of n, u and v
# Arrays of tables headed by what they are rather than their key: (title, what having none means)
ENTRY_HEADS = {
    "boundaries.data": (
        "Tables",
        "No tables. A table reads a CSV profile whose columns this entry's expressions can use.",
    ),
}
PRESET_LINES = 32  # Preset rows kept, by signature

# What the key editor offers for a table the input does not set yet, by the catalog's `form`.
FORM_PLACEHOLDERS = {
    "table": "a TOML table: {key = value, ...}",
    "array": "an array of tables: [{key = value, ...}, ...]",
    "named": "entries under names you choose: {name = value, ...}",
}


def _components(literal: str, n: int) -> list[str]:
    """A default such as `[0.0, 0.0]` as each component's placeholder (none for anything else)."""
    try:
        value = tomllib.loads(f"v = {literal}")["v"] if literal.startswith("[") else None
    except tomllib.TOMLDecodeError:
        value = None
    if isinstance(value, list) and len(value) == n:
        return [display_value(v) for v in value]
    return [""] * n


@dataclass
class RestartStatus:
    """Whether this build continues a run's last restart (`file.info`'s `continuable`), and why not."""

    path: str
    continuable: bool | None  # None: the build does not say (an older Mallard), or the file was not read
    reasons: list[str] = field(default_factory=list)


class RestartError(RuntimeError):
    pass


class UnsavedChanges(RestartError):
    pass


@dataclass
class ActiveRun:
    record: RunRecord
    job: Job
    follower: RunLogFollower
    state: JobState = JobState.RUNNING
    # The run log's start records once this part has started: a continued run's log holds the parts before.
    starts: int = 1
    backend: Backend | None = None  # where it runs, when not this machine

    @property
    def started(self) -> bool:
        return self.follower.state.starts >= self.starts


def entries_noun(paths: list[str]) -> str:
    """What entries of the input are called together: their array's name when they share one that reads as a
    plural (`probes`, `regions`), else entries."""
    tables = {p.split("[")[0].split(".")[0] for p in paths}
    table = tables.pop() if len(tables) == 1 else ""
    return table.replace("_", " ") if table.endswith("s") else "entries"


class Session:
    def __init__(
        self,
        project_dir: Path,
        mallard: Mallard,
        input_name: str | None = None,
        executables: Executables | None = None,
    ) -> None:
        self.mallard = mallard
        self.executables = executables  # None: `mallard` runs every case, whatever its dimension
        self.dim: int | None = None
        self.project = Project.open(project_dir)
        inputs = self.project.inputs
        name = input_name or (inputs[0] if inputs else "input.toml")
        self.input_path = self.project.root / name
        if name not in inputs and self.input_path.is_file():
            self.project.data["inputs"] = [*inputs, name]
            self.project.save()
        self.doc = InputDocument(self.input_path)
        self.mallard.case_input = self.input_path
        self.doc.restore_recovery()
        recent.add(self.input_path)
        self.catalog: dict[str, KeyInfo] = {}
        self.launch = LaunchOptions()  # the machine checks size the run for
        self.throughput: Throughput | None = None  # what launch.throughput rests on
        self.preferred_units: dict[Dim, str] = {}  # settings.toml's [units]: where empty fields start
        self.shown_units: dict[str, str] = {}  # by key path: the unit its field shows, as last chosen or typed
        self.general: dict[str, KeyInfo] = {}  # every key Mallard knows, for sections the input does not set
        self.general_error = ""  # why this build gave no general catalog
        self.presets: dict[str, PresetView] = {}  # by preset key, for the text they were resolved from
        self._presets_text = ""
        self._preset_lines: dict[tuple[str, tuple[Any, ...]], str] = {}
        self._log_presets: dict[Path, tuple[tuple[int, int], tuple[str, list[str]] | None]] = {}
        self.catalog_stale = False
        self.case_catalog = False  # `catalog` is the case's own, not the general catalog standing in for it
        self.entry_reads: dict[tuple[str, str], frozenset[str] | None] = {}  # (catalog path, signature): keys read
        self.report: CheckReport | None = None
        self.structure: CheckReport | None = None  # the last check whose setup completed
        self.view_dir = Path(tempfile.mkdtemp(prefix="mallard-gui-view-"))
        self.backend = LocalBackend(mallard.executable, mallard.threads)
        self.active: dict[str, ActiveRun] = {}
        self._data: DataManager | None = None
        self.viewers: dict[str, Viewer] = {}
        self._analyzers: dict[tuple[str, ...], Analyzer] = {}
        self.postjobs = PostJobs()
        self.boundary_values: dict[str, Any] | None = None  # `case.boundary_values` of the last check
        self.case_files: dict[str, Any] | None = None  # `case.files` of the last check
        self.species: Species | None = None  # the mechanism's species (`list species`); None: not known
        self.case_fields: dict[str, Any] | None = None  # `list fields input.toml`; None: not known
        self.build_fields: dict[str, Any] | None = None  # `list fields`, the build's catalog
        self.species_error = ""  # why the species are not known
        self.comp_basis: dict[str, str] = {}  # a composition table's X or Y chosen while it sets neither
        self.oneof_pick: dict[tuple[str, int], int] = {}  # (table, set of alternatives): the branch chosen
        self._restarts: dict[tuple[str, int, int], RestartStatus] = {}
        self.gas_models: dict[str, Any] | None = None  # `mallard list models` of the input as checked
        self.table_report: dict[str, Any] | None = None  # `mallard table check` of its flamelet table
        self._table_reports: dict[tuple[str, float], dict[str, Any] | None] = {}
        self.select_mallard()
        self.load_units()

    def select_mallard(self) -> bool:
        """The executable for the case's dimension (Settings' per-dimension paths, else the front end); True
        when it changed."""
        if self.executables is None:
            return False
        self.dim = self.executables.dimension(self.doc.data, self.input_path.parent)
        path = self.executables.for_dim(self.dim)
        if path == self.mallard.executable:
            return False
        self.mallard.close()
        self.mallard = Mallard(path, threads=self.mallard.threads)
        self.mallard.case_input = self.input_path
        self.backend = LocalBackend(path, self.mallard.threads)
        return True

    @property
    def data(self) -> DataManager:
        """The data manager, opened on first use (it reads remotes.toml and the cache index)."""
        if self._data is None:
            self._data = DataManager(self.project)
        return self._data

    # Catalog and check

    @property
    def checked_path(self) -> Path:
        """The input as edited: the recovery file beside it while there are unsaved edits, else the file."""
        recovery = self.doc.recovery_path
        return recovery if self.doc.dirty and recovery.is_file() else self.input_path

    @property
    def catalog_in_check(self) -> bool:
        """Whether `check` gives the case's key catalog from its own setup (`--catalog`), so no `list keys` of
        the input sets the case up a second time."""
        return self.mallard.capabilities().catalog

    def refresh_catalog(self) -> list[Diagnostic]:
        """The keys this input reads; a failing input keeps the last good catalog."""
        catalog, diags = self.mallard.list_keys(self.checked_path)
        self._use_catalog(catalog)
        return self._named_as_input(diags)

    def _use_catalog(self, catalog: dict[str, KeyInfo] | None) -> None:
        if not self.general:
            general, failed = self.mallard.list_keys(None)
            self.general = general or {}
            self.general_error = "" if general else "; ".join(d.message for d in failed) or "no key catalog"
        if catalog is not None:
            self.catalog = catalog
            self.catalog_stale = False
            self.case_catalog = True
            self.refresh_entry_reads()
        else:
            self.catalog_stale = True
            if not self.catalog:
                general, _ = self.mallard.list_keys(None)
                self.catalog = general or {}
        self.refresh_species()
        self.refresh_fields()

    def _named_as_input(self, diags: list[Diagnostic]) -> list[Diagnostic]:
        """Mallard names the file it read: while there are unsaved edits that is the hidden recovery file, which
        the user never opened. Its messages name the input instead."""
        read, shown = self.checked_path.name, self.input_path.name
        if read == shown:
            return diags
        return [replace(d, message=d.message.replace(read, shown)) for d in diags]

    def typed_paths(self) -> frozenset[str]:
        """The catalog paths of tables whose keys depend on their `type`."""
        stamp = (id(self.general), id(self.catalog))
        if getattr(self, "_typed_stamp", None) != stamp:
            self._typed_cache = frozenset(
                k.removesuffix(".type")
                for c in (self.general, self.catalog)
                for k, v in c.items()
                if k.endswith(".type") and v.values
            )
            self._typed_stamp = stamp
        return self._typed_cache

    def refresh_entry_reads(self) -> None:
        """What each kind of typed table reads where the input has several kinds at one path: one `list keys` of
        a scratch input per kind not seen yet."""
        data = self.doc.data
        run = self._scratch_runner(self.mallard.list_keys)
        for cp in self.typed_paths():
            if not typed.mixed(data, cp):
                continue
            for table in typed.instances(data, cp):
                sig = (cp, typed.signature(table))
                if sig in self.entry_reads:
                    continue
                try:
                    catalog, _ = run(tomlkit.dumps(typed.uniform(data, cp, table)))
                except (MallardError, OSError):
                    catalog = None
                self.entry_reads[sig] = (
                    frozenset(k.rpartition(".")[2] for k in catalog if k.rpartition(".")[0] == cp) if catalog else None
                )

    def reads(self, path: str) -> frozenset[str] | None:
        """The keys a typed table reads, as Mallard reports them for this input: per kind where the input mixes
        kinds (kept while the input fails), else the case catalog's. None when not known (the general catalog's
        `for_types` says where a key is known to apply, not where it is not). A table the input leaves out has no
        type yet: its type alone."""
        cp = self.catalog_key(path)
        table = self.doc.get(path)
        if table is None and cp in self.typed_paths():
            return frozenset({"type"})
        if not isinstance(table, dict) or cp not in self.typed_paths():
            return None
        found: frozenset[str] | None = None
        if typed.mixed(self.doc.data, cp):
            found = self.entry_reads.get((cp, typed.signature(table)))
        elif self.case_catalog and not self.catalog_stale:
            found = frozenset(k.rpartition(".")[2] for k in self.catalog if k.rpartition(".")[0] == cp) or None
        return found

    def refresh_species(self) -> None:
        """The mechanism's species, for composition editors and species names; a mechanism that does not load
        leaves them unknown, with Mallard's error."""
        try:
            self.species = self.mallard.list_species(self.checked_path)
            self.species_error = "" if self.species is not None else "this mallard has no list species"
        except (SetupError, MallardError) as e:
            self.species, self.species_error = None, str(e)

    def refresh_fields(self) -> None:
        """The case's output fields; a case that does not set up keeps the last it had."""
        try:
            self.case_fields = self.mallard.list_fields(self.checked_path) or self.case_fields
            if self.build_fields is None:
                self.build_fields = self.mallard.list_fields(None)
        except (MallardError, OSError):
            pass

    def field_targets(self) -> set[str]:
        """The kinds of entry Mallard lists output fields for (`available` of `mallard list fields`)."""
        listed = (self.case_fields or self.build_fields or {}).get("fields") or []
        return {str(t) for d in listed if isinstance(d, dict) for t in d.get("available") or ()}

    def field_catalog(self, path: str) -> FieldCatalog | None:
        """What a field list (`write_data[2].fields`, `probes[0].fields`, `statistics.spectra.fields`) can name:
        a `fields` key under a table Mallard lists fields for; None for any other key."""
        key = self.catalog_key(path)
        target, leaf = key.split(".", 1)[0], key.rpartition(".")[2]
        listed = self.case_fields or self.build_fields
        info = self.info(path)
        if info is not None and info.references is not None:
            field_list = info.references == "fields" and info.type == "array"
        else:
            field_list = leaf == "fields"
        if not field_list or listed is None or target not in self.field_targets():
            return None
        where = self._writes_where(path) if key == "write_data.fields" else None
        return FieldCatalog(listed, self.build_fields, target, where)

    def _writes_where(self, fields: str) -> Where | None:
        """What a `[[write_data]]` entry's regions are, as the check reports them: the whole mesh; boundary zones,
        walls or not; regions of faces (a dimension below the case's) or of cells. None before a check."""
        entry = format_path(parse_path(fields)[:-1])
        el = self.doc.get(entry)
        if not isinstance(el, dict) or self.structure is None:
            return None
        if "region" not in el and "regions" not in el:
            return Where(False, False, "this entry writes the whole mesh")
        listed = el.get("regions") if "regions" in el else [el.get("region")]
        dim = self.structure.dim or self.case_dim
        conditions = {b["zone"]: str(b.get("condition") or "") for b in self.structure.boundaries}
        reported = {str(r["name"]): r for r in self.structure.regions}
        inline = setup_regions.selector_path(self.doc.data, self.doc.resolve(entry)) + ".region"
        faces: list[bool | None] = []
        walls: list[bool | None] = []
        why = ""
        for v in listed if isinstance(listed, list) else []:
            name = v if isinstance(v, str) else ""
            if name in conditions:
                faces.append(True)
                walls.append(conditions[name].startswith("wall"))
                why = why or ("" if walls[-1] else f"zone {name} is not a wall")
                continue
            r = reported.get(name) if name else reported.get(inline) if "region" in el else None
            if r is None or not isinstance(r.get("dimension"), int) or dim is None:
                faces.append(None)
                walls.append(None)
                continue
            faces.append(r["dimension"] < dim)
            walls.append(False)
            what = f"region {name}" if name else "its region"
            why = why or (f"{what} is not a wall zone" if faces[-1] else f"{what} covers cells, not faces")
        return Where(
            None if None in faces else all(faces),
            None if None in walls else all(walls),
            f"this entry: {why}" if why else "",
        )

    def field_entries(self, path: str) -> list[str]:
        value = self.doc.get(path)
        return [str(v) for v in value] if isinstance(value, list) else []

    def set_fields(self, path: str, entries: list[str]) -> None:
        """A field list as picked, written as the TOML array of its entries."""
        self.set_value(path, toml_array(entries) if entries else "")

    def check(self) -> CheckReport:
        if self.select_mallard():
            self.refresh_catalog()
            self.load_units()
        written = self.view_dir / "catalog.json" if self.catalog_in_check else None
        if written is not None:
            written.unlink(missing_ok=True)
            report = self.mallard.check(self.checked_path, self.view_dir, self.launch.args(), catalog=written)
            self._use_catalog(read_catalog(written) if report.data.get("setup_done") else None)  # partial else
        else:
            report = self.mallard.check(self.checked_path, self.view_dir, self.launch.args())
        self.report = report
        try:
            self.gas_models = self.mallard.gas_models(self.checked_path)
        except Superseded:
            raise
        except MallardError as e:
            self.gas_models = None
            note = f"{e}, so Physics shows the gas keys in place of the gas model choice"
            self.report.diagnostics.append(Diagnostic("warning", "", note, source="gui"))
        self.table_report = self._table_check()
        self.report.diagnostics = self._named_as_input(self.report.diagnostics)
        read, shown = self.checked_path.name, self.input_path.name
        for d in self.report.data.get("diagnostics") or []:
            if isinstance(d.get("message"), str):
                d["message"] = d["message"].replace(read, shown)
        self.link_diagnostics(self.report)
        if self.report.data.get("setup_done"):
            self.structure = self.report
        self.refresh_boundary_values()
        return self.report

    def expression_error(self, path: str, typed: str | list[str]) -> str:
        """What `mallard check` says of the key at `path` with the text being typed into its field (a vector: its
        components), the input left as it is: Mallard's parser on an expression before it is entered. '' when
        it says nothing of the key, or the text is a number."""
        texts = [typed] if isinstance(typed, str) else typed
        values = [parse_value(t.strip(), None) if t.strip() else 0 for t in texts]
        if not any(isinstance(v, str) for v in values):
            return ""
        scratch = InputDocument(self.input_path, text=self.doc.text)
        scratch.set(path, values[0] if isinstance(typed, str) else values)
        report, name = self._scratch_runner(lambda p: (self.mallard.check(p), p.name))(scratch.text)
        self.link_diagnostics(report)
        want = scratch.resolve(path)
        found = []
        for d in report.diagnostics:
            try:
                got = scratch.resolve(d.key) if d.key else None
            except (KeyError, ValueError):
                continue
            if got is not None and got[: len(want)] == want and d.severity in ("error", "warning"):
                found.append(d)
        found.sort(key=lambda d: d.severity != "error")
        return f"{found[0].code}: {found[0].message.replace(name, self.input_path.name)}" if found else ""

    # Mallard's own answers, from builds that give them (capability detection: `initialize`'s methods)

    @property
    def _text(self) -> str | None:
        """The editor's text when it differs from the file, for the session's case."""
        return self.doc.text if self.doc.dirty else None

    def load_units(self) -> bool:
        """The units and their exact factors from `units.catalog`; the bundled table for builds without it."""
        return units.use_catalog(self.mallard.units_catalog())

    def refresh_boundary_values(self) -> dict[str, Any] | None:
        """Each `[[boundaries]]` entry's values at its faces (`case.boundary_values`), when the case lets flow in
        somewhere; None for builds without the request or a case whose setup fails."""
        from .setup.inflow import INFLOW_TYPES

        self.boundary_values = None
        if not any(e.kind in INFLOW_TYPES for e in self.doc.elements("boundaries")):
            return None
        if self.report is not None and self.report.errors:
            return None
        try:
            self.boundary_values = self.mallard.boundary_values(
                self.input_path, self._text, self.view_dir / "boundary_values"
            )
        except MallardError:
            self.boundary_values = None
        return self.boundary_values

    def refresh_case_files(self) -> dict[str, Any] | None:
        """The input and every file its setup read (`case.files`); None for builds without the request."""
        try:
            self.case_files = self.mallard.case_files(self.input_path, self._text)
        except MallardError as e:
            self.case_files = {"error": str(e)}
        return self.case_files

    def restart_status(self, record: RunRecord) -> RestartStatus:
        """Whether this build continues `record`'s last restart: `file.info`'s `continuable` and its
        `incompatibilities`, asked again only when the file changes."""
        entry = str(record.last_restart.get("path", ""))
        if not entry or record.home.get("remote", "local") != "local":
            return RestartStatus(entry, None)
        path = self.project.root / record.home.get("directory", f"runs/{record.name}") / entry.removeprefix("./")
        try:
            st = path.stat()
        except OSError:
            return RestartStatus(str(path), False, [f"{entry}: missing"])
        key = (str(path), st.st_size, st.st_mtime_ns)
        if key in self._restarts:
            return self._restarts[key]
        status = RestartStatus(str(path), None)
        try:
            data = self.mallard.file_info(path)
        except MallardError as e:
            status = RestartStatus(str(path), False, [str(e)])
        else:
            if isinstance(data.get("continuable"), bool):
                reasons = [str(r) for r in data.get("incompatibilities") or []]
                status = RestartStatus(str(path), data["continuable"], reasons)
        self._restarts[key] = status
        return status

    def continue_state(self, record: RunRecord, live: bool) -> dict[str, Any]:
        """Whether Continue is enabled for a run, and every reason it is not: a running run, an outcome that
        cannot continue, no restart, or what this build's `file.info` finds against the restart (also
        `continue_refused`, the reasons the page shows)."""
        why: list[str] = []
        refused: list[str] = []
        if live:
            why.append("the run is running")
        else:
            if record.outcome not in RESUMABLE:
                why.append(f"it ended {record.outcome or 'without an outcome'}; continue needs {', '.join(RESUMABLE)}")
            if not record.last_restart.get("path"):
                why.append("no restart recorded")
            if not why:
                status = self.restart_status(record)
                if status.continuable is False:
                    refused = status.reasons or ["this Mallard does not continue from it"]
                    why += refused
        return {"can_continue": not why, "continue_why": why, "continue_refused": refused}

    def run_controls(self, name: str) -> dict[str, Any]:
        """The controls run `name` answers: every request through `mallard ctl` where its Mallard has it, else the
        control files of this build's runs (`initialize`'s)."""
        if self.run_backend(name).ctl is not None:
            return {"stop": True, "checkpoint": True, "via": "mallard ctl"}
        caps = self.mallard.capabilities()
        return {"stop": caps.control_file("STOP"), "checkpoint": caps.control_file("CHECKPOINT"), "via": "file"}

    def preload_throughput(self) -> Throughput:
        """The throughput the cost uses before any is measured or given: this project's earlier runs', else the
        nearest measured run's of the throughput table."""
        if self.throughput is None or self.throughput.kind == "estimated":
            data = self.report.data if self.report else {}
            cells = int((data.get("cost") or {}).get("cells") or 0)
            dim = int((data.get("environment") or {}).get("build", {}).get("dim") or self.dim or 0)
            logs = [
                (r.name, self.project.root / r.home.get("directory", f"runs/{r.name}") / "mallard.jsonl")
                for r in self.project.runs()
                if r.home.get("remote", "local") == "local"
            ]
            gpu = bool((data.get("memory") or {}).get("device_memory"))
            species = len(self.species.names) if self.species else 0
            self.throughput = from_runs(logs, cells, dim) or from_table(
                self.doc.data, dim, gpu, self.backend.threads, species
            )
            self._use(self.throughput)
        return self.throughput

    def _use(self, throughput: Throughput) -> None:
        self.throughput = throughput
        self.launch.throughput = throughput.value
        self.launch.throughput_note = throughput.note()

    def give_throughput(self, value: float) -> None:
        """A throughput typed in; 0 goes back to the estimate."""
        if value > 0:
            self._use(Throughput(value, "given", "typed in"))
        else:
            self.throughput = None
            self.preload_throughput()

    def measure_throughput(
        self, on_progress: Callable[[Summary | None, int], None], cancel: threading.Event, time_cap: float = TIME_CAP
    ) -> Throughput:
        """Times this case's steady stepping on one rank of this machine; later checks cost the run with it."""
        cells = int(((self.report.data if self.report else {}).get("cost") or {}).get("cells") or 0)
        estimate = self.preload_throughput().value if self.throughput is None else self.throughput.value
        data = self.mallard.data_dir()
        result = measure_throughput(
            self.mallard.executable,
            self.checked_path,
            self.backend.threads,
            interval_for(estimate, cells),
            on_progress,
            cancel,
            time_cap=time_cap,
            env={"MALLARD_DATA_DIR": str(data)} if data else None,
        )
        self._use(result)
        return result

    def knows(self, path: str) -> bool:
        """A key or a section of the key catalog (the case's or the general one)."""
        if path in self.catalog or path in self.general:
            return True
        prefix = path + "."
        return any(k.startswith(prefix) for k in (*self.catalog, *self.general))

    def link_diagnostics(self, report: CheckReport) -> None:
        """The keys each diagnostic is about: the structured key the build gives (null for none), else, from builds
        before structured keys, those its text names, the first full key named as its key."""
        for d in report.diagnostics:
            if d.structured:
                d.refs = (d.key,) if d.key else ()
                continue
            refs = referenced_keys(d.message, self.knows)
            if d.key is None:
                d.key = next((r for r in refs if "." in r or "[" in r), None)
            d.refs = tuple(dict.fromkeys([d.key, *refs] if d.key else refs))

    @property
    def diagnostics(self) -> list[Diagnostic]:
        return self.report.diagnostics if self.report else []

    @property
    def run_blocked(self) -> str:
        """Why Run is disabled, or '' when it is not: errors block, warnings never do."""
        if self.report is None:
            return "check first"
        if self.report.errors:
            n = self.report.errors
            return f"{n} error{'s' if n > 1 else ''}"
        return ""

    def diagnostic_for(self, path: str) -> Diagnostic | None:
        """The worst diagnostic attached to the key at `path` (any path syntax)."""
        try:
            want = self.doc.resolve(path)
        except (KeyError, ValueError):
            return None
        found = None
        for d in self.diagnostics:
            if not d.key:
                continue
            try:
                got = self.doc.resolve(d.key)
            except (KeyError, ValueError):
                continue
            if got == want and (found is None or d.severity == "error"):
                found = d
        return found

    def node_of(self, d: Diagnostic) -> str | None:
        """The case-tree node a diagnostic belongs to (and counts in the badge of)."""
        return self.node_of_key(d.key or "")

    def link_of(self, d: Diagnostic) -> str | None:
        """Where a click on a diagnostic goes: its node, else that of the first key its text names."""
        return self.node_of(d) or self.node_of_key(next(iter(d.refs), ""))

    def node_of_key(self, key: str) -> str | None:
        """The case-tree node holding a key, an element or a section."""
        if not key:
            return None
        try:
            segments = self.doc.resolve(key)
        except (KeyError, ValueError):
            try:
                segments = [s for s in parse_path(key) if isinstance(s, str)]
            except ValueError:
                return None
        if not segments:
            return None
        head = segments[0]
        if head == "boundaries" and len(segments) > 1 and isinstance(segments[1], int):
            el = self.doc.get(f"boundaries[{segments[1]}]") or {}
            return f"zone:{el.get('name', segments[1])}"
        if isinstance(head, str) and len(segments) > 1 and isinstance(segments[1], int):
            return f"el:{head}[{segments[1]}]"
        return f"section:{self.section_of(str(head))}"

    @staticmethod
    def section_of(table: str) -> str:
        return next((sid for sid, _, tables in SECTIONS if table in tables), table)

    def spans_of(self, node_id: str) -> list[tuple[int, int]]:
        """The input's lines a case-tree node stands for: a section's tables, an element, a zone's condition."""
        kind, _, ident = node_id.partition(":")
        if kind == "section":
            tables = next((t for s, _, t in SECTIONS if s == ident), (ident,))
            return self.doc.spans_of([t for t in tables if t in self.doc.data])
        if kind == "zone":
            el = next((e for e in self.doc.elements("boundaries") if e.label == ident), None)
            return self.doc.spans_of([f"boundaries[{el.index}]"]) if el else []
        if kind in ("el", "region") and self.doc.has(ident):
            return self.doc.spans_of([ident])
        return []

    def node_at_line(self, line: int) -> str | None:
        """The case-tree node of what is written at a 1-based line of the input."""
        path = self.doc.path_at_line(line)
        return self.node_of_key(format_path(path)) if path else None

    # Editing

    def info(self, path: str) -> KeyInfo | None:
        """A key's catalog entry: the case's (whether the input sets it, what this case reads), with what only the
        general catalog says (dimensions, per-dimension defaults, descriptions) filled in from it, and the
        dimension from the input reference's Units table (`unit_keys`) where the catalog gives none; a key the
        reference gives as a plain number of a fixed unit (an angle in degrees) has no dimension to convert."""
        key = self.catalog_key(path)
        case, general = self.catalog.get(key), self.general.get(region_form(key, self.general))
        if case is None or general is None:
            merged = case or general
        else:
            merged = KeyInfo(
                **{**vars(general), **{k: v for k, v in vars(case).items() if v not in (None, [], {}, "")}}
            )
            merged.set = case.set
            if case.default is not None:  # what this input reads, not another input's example
                merged.defaults_by_dim = {}
        if merged is not None and region_form(key, unit_keys.FIXED) in unit_keys.FIXED:  # degrees, not radians
            merged = replace(merged, dimension=None)
        elif (
            merged is not None
            and not merged.dimension
            and (d := region_form(key, unit_keys.DIMENSIONS)) in unit_keys.DIMENSIONS
        ):
            merged = replace(merged, dimension=unit_keys.DIMENSIONS[d])
        return merged

    def show_unit(self, path: str, unit: str) -> None:
        """The unit a dimensional key's field shows; the input keeps its SI value."""
        info = self.info(path)
        found = dimension_of(info.dimension if info else None)
        if found is None or parse_unit(unit).dim != found[1]:
            raise ValueError(f"{unit} is not a unit of {found[0] if found else 'a dimensionless key'}")
        self.shown_units[path] = unit

    def required(self, path: str) -> bool:
        """Whether this case must set a key. The general catalog's `required` holds wherever a key is read at all
        (`initialize.file` only for a restart), so where the case reads the key's table its own catalog decides;
        the general catalog only speaks for a table the input has but the case's catalog does not know yet (an
        entry just added) or a key in it the case's catalog does not list, or one it lists untyped that a
        diagnostic names (its read failed: `when` of an empty `[[triggers]]`)."""
        key = self.catalog_key(path)
        parent = key.rpartition(".")[0]
        if self.case_catalog and parent in self.catalog:
            info = self.catalog.get(key)
            typed = info is not None and bool(info.type or info.default is not None or info.required or info.unset)
            stated = self.states_applicability()  # Mallard #1843 lists the keys past a missing one, required
            if info is not None and (typed or stated or path not in {d.key for d in self.diagnostics}):
                return info.required
        info = self.general.get(key)
        segments = parse_path(path)
        if info is None or len(segments) < 2 or not self.doc.has(format_path(segments[:-1])):
            return False
        if info.required_for:
            table = self.doc.get(format_path(segments[:-1]))
            return isinstance(table, dict) and table.get("type") in info.required_for_in(self.case_dim)
        return info.required

    def catalog_key(self, path: str) -> str:
        """A key as the catalogs name it: indices dropped, a named table's entry as its placeholder
        (`regions.box.center` -> `regions.<name>.center`)."""
        index = self._index()
        out: list[str] = []
        for seg in parse_path(path):
            if isinstance(seg, str):
                kids = index.get(".".join(out), []) if out else []
                out.append(seg if seg in kids else next((k for k in kids if k.startswith("<")), seg))
        return ".".join(out)

    def children(self, path: str) -> list[str]:
        """The keys directly under a table, as the catalogs name them (`<name>` for a named entry), in their order."""
        index = self._index()
        return index.get(self.catalog_key(path), [])

    def _index(self) -> dict[str, list[str]]:
        stamp = (id(self.catalog), len(self.catalog), id(self.general), len(self.general))
        if getattr(self, "_index_stamp", None) != stamp:
            index: dict[str, list[str]] = {}
            for key in sorted({*self.general, *self.catalog}):
                parent, _, leaf = key.rpartition(".")
                index.setdefault(parent, []).append(leaf)
            self._index_cache, self._index_stamp = index, stamp
        return self._index_cache

    @property
    def case_dim(self) -> int | None:
        """The case's dimension: its executable's, else the check's."""
        if self.dim:
            return self.dim
        for report in (self.structure, self.report):
            if report is not None and report.dim:
                return int(report.dim)
        return None

    @property
    def nondimensional(self) -> bool:
        return bool(self.doc.get("physics.units") == "nondimensional")

    def form(self, path: str) -> str | None:
        """A table's form as the catalog gives it: "table", "array" (of tables) or "named"; None from builds
        whose catalog has no forms, and for keys that are not tables. The case's catalog leaves out the form of a
        table the input does not set; the general catalog has it."""
        key = self.catalog_key(path)
        for catalog in (self.catalog, self.general):
            info = catalog.get(key)
            if info is not None and info.form:
                return info.form
        return None

    def is_array(self, path: str) -> bool:
        """Whether a key is an array of tables: the input or the catalog's `form` says so; for catalogs without
        forms, a key with keys of its own whose type is an array, or that has `name` or `region` keys."""
        value = self.doc.get(path)
        if isinstance(value, list) and value:
            return all(isinstance(e, dict) for e in value)
        if isinstance(value, dict):
            return False
        form = self.form(path)
        if form is not None:
            return form == "array"
        kids = self.children(path)
        if not kids:
            return False
        info = self.info(path)
        return (info is not None and info.type == "array") or any(k in kids for k in ("name", "region"))

    def is_named(self, path: str) -> bool:
        """Whether a table holds entries under names the input chooses (`[regions] name = {...}`)."""
        return self.form(path) == "named" or any(k.startswith("<") for k in self.children(path))

    def entry_type(self, path: str) -> str | None:
        """The type of a named table's entries when they are values (`units = {n_m = "mm"}`), from the entries the
        catalog has; None for a table of tables (`[regions]`) or one that is not named."""
        kids = self.children(path) if self.is_named(path) else []
        infos = [self.info(f"{path}.{k}") for k in kids if not k.startswith("<")]
        if not kids or len(infos) < len(kids) or any(i is None or i.type in (None, "table") for i in infos):
            return None
        types = {i.type for i in infos if i is not None}
        return types.pop() if len(types) == 1 else ""

    def is_table(self, path: str) -> bool:
        """Whether a key is a table of keys the inspector lists one by one (not a value, an array or named)."""
        value = self.doc.get(path)
        if isinstance(value, dict):
            return not self._is_leaf_table(path)
        if value is not None:
            return False
        return bool(self.children(path)) and not self.is_array(path)

    def set_value(self, path: str, text: str, unit: str | None = None) -> None:
        """Set a key from a field's text, typed by the catalog, and save the file in place. A dimensional key
        takes a quantity (`1 cm`) or a number in the selected `unit`."""
        info = self.info(path)
        text = text.strip()
        if text == "" and self.doc.has(path):
            self.doc.delete(path)
        elif text != "":
            if info is not None and info.dimension and unit is not None:
                try:
                    value, used = store(text, unit, info.dimension, self.nondimensional)
                except UnitError as e:
                    raise ValueError(str(e)) from None
                if used:
                    self.shown_units[path] = used
                if isinstance(value, str) and info.type == "number" and value == text:
                    value = parse_value(text, None)  # an expression, as typed
            else:
                type_ = info.type if info else None
                if info is not None and info.expression is not None and type_ == "number":
                    type_ = None  # a number or an expression, which Mallard's check validates
                value = parse_value(text, type_)
            self.doc.set(path, value)
            segments = parse_path(path)
            where = choices.branch_of(self.alternatives(format_path(segments[:-1])), str(segments[-1]))
            if where is not None and len(segments) > 1:
                self.oneof_pick[(format_path(segments[:-1]), where[0])] = where[1]
        self.doc.commit()

    def _vector_unit(self, path: str, info: KeyInfo | None) -> tuple[str, list[str]] | None:
        """The unit a dimensional vector's boxes show, one for every component, and the units offered."""
        if info is None or self.nondimensional:
            return None
        f = field_of(None, info.dimension, False, self.preferred_units, self.shown_units.get(path, ""))
        return (f.unit, f.choices) if f is not None and f.choices else None

    def _shown(self, v: Any, info: KeyInfo, unit: str) -> str:
        found = dimension_of(info.dimension)
        if found and isinstance(v, (int, float)) and not isinstance(v, bool):
            return units.from_si(v, unit, found[1])
        return display_value(v)

    def set_vector(self, path: str, texts: list[str], unit: str = "") -> list[str]:
        """A vector key from its components as typed, numbers in `unit` (or each in a unit typed after it), written
        in SI: the TOML array once every one is valid (all empty: the key goes); else nothing is written and each
        component's problem is returned."""
        vec = vector_of(region_form(self.catalog_key(path), SHAPED), None, len(texts))
        info = self.info(path)
        expressions = bool(info and info.expression is not None)
        integer = bool(vec and vec.integer)
        if all(not t.strip() for t in texts):
            if self.doc.has(path):
                self.doc.delete(path)
                self.doc.commit()
            return [""] * len(texts)
        if unit and not integer and info is not None and info.dimension and not self.nondimensional:
            parsed = [self._si_component(path, t, unit, info.dimension, expressions) for t in texts]
        else:
            parsed = [component(t, expressions, integer) for t in texts]
        errors = [e for _, e in parsed]
        if any(errors):
            return errors
        self.doc.set(path, [v for v, _ in parsed])
        self.doc.commit()
        return errors

    def _si_component(self, path: str, text: str, unit: str, dimension: str, expressions: bool) -> tuple[Any, str]:
        """A dimensional component in SI: a number in `unit`, or with its own unit (which the boxes then show)."""
        if not text.strip():
            return None, "needed"
        try:
            value, used = store(text, unit, dimension, False)
        except UnitError as e:
            return None, str(e)
        if isinstance(value, str):
            return component(text, expressions)
        if used and (used != unit or path not in self.shown_units):
            self.shown_units[path] = used
        return value, ""

    def set_points(self, path: str, rows: list[list[str]], unit: str = "") -> list[list[str]]:
        """A list of points from its rows of components as typed (numbers in `unit`, written in SI): blank rows
        dropped, the array written once every component of the others is a number (none left: the key goes); else
        each component's problem."""
        rows = [r for r in rows if any(t.strip() for t in r)]
        info = self.info(path)
        if unit and info is not None and info.dimension and not self.nondimensional:
            parsed = [[self._si_component(path, t, unit, info.dimension, False) for t in r] for r in rows]
        else:
            parsed = [[component(t, False) for t in r] for r in rows]
        errors = [[e for _, e in r] for r in parsed]
        if any(any(r) for r in errors):
            return errors
        if rows:
            self.doc.set(path, [[v for v, _ in r] for r in parsed])
        elif self.doc.has(path):
            self.doc.delete(path)
        else:
            return errors
        self.doc.commit()
        return errors

    # Compositions: a table's X or Y (Mallard takes exactly one), one undo step per edit

    def composition(self, table: str) -> tuple[str, dict[str, Any]]:
        value = self.doc.get(table)
        value = value if isinstance(value, dict) else {}
        basis = next((b for b in choices.BASES if b in value), None) or self.comp_basis.get(table, "X")
        fractions = value.get(basis)
        return basis, dict(fractions) if isinstance(fractions, dict) else {}

    def write_composition(self, table: str, basis: str, fractions: dict[str, Any]) -> None:
        if basis not in choices.BASES:
            raise ValueError(f"{basis}: a composition is X (mole fractions) or Y (mass fractions)")
        for b in choices.BASES:
            if self.doc.has(f"{table}.{b}"):
                self.doc.delete_entry(f"{table}.{b}")
        if fractions:
            self.doc.set(f"{table}.{basis}", fractions)
        self.comp_basis[table] = basis
        self.doc.commit()

    def set_fraction(self, table: str, species: str, text: str) -> None:
        """A species' fraction as typed (a number or an expression); empty removes the species."""
        basis, f = self.composition(table)
        if text.strip():
            f[species] = choices.parse_fraction(text)
        else:
            f.pop(species, None)
        self.write_composition(table, basis, f)

    def add_species(self, table: str, species: str) -> None:
        basis, f = self.composition(table)
        if species and species not in f:
            f[species] = 0.0
            self.write_composition(table, basis, f)

    def rename_species(self, table: str, old: str, new: str) -> None:
        basis, f = self.composition(table)
        if not new or new == old or old not in f:
            return
        if new in f:
            raise ValueError(f"{new} is in the composition already")
        self.write_composition(table, basis, {(new if k == old else k): v for k, v in f.items()})

    def normalize_composition(self, table: str) -> None:
        basis, f = self.composition(table)
        self.write_composition(table, basis, choices.normalized(f))

    def switch_basis(self, table: str, basis: str, clear: bool = False) -> bool:
        """Give the composition as `basis` (X or Y): converted with the species' molar masses where Mallard gives
        them, else only with `clear` (the values go); False when it needs that choice."""
        old, f = self.composition(table)
        if basis == old:
            return True
        if not f:
            self.comp_basis[table] = basis
            return True
        new = choices.converted(f, basis, self._molar_masses())
        if new is None and not clear:
            return False
        self.write_composition(table, basis, new or {})
        return True

    def set_text(self, text: str) -> None:
        self.doc.set_text(text)
        self.doc.commit()

    def assign_zone(self, zone: str, condition: str) -> None:
        """Give a zone without a condition its `[[boundaries]]` element."""
        self.doc.append_element("boundaries", {"name": zone, "type": condition})
        self.doc.commit()

    # The document: saved, saved as, reverted

    def save(self) -> None:
        self.doc.save()

    def save_as(self, path: Path, copy_project: bool = False) -> bool:
        """Write the input to `path`. In this project's directory it becomes the case's input (and one of the
        project's inputs); elsewhere, with `copy_project`, the project's files are copied beside it first so its
        relative paths hold. Returns whether the input is still in this project."""
        path = path.resolve()
        if path.parent == self.project.root:
            self.doc.save(path)
            self.input_path = path
            if path.name not in self.project.inputs:
                self.project.data["inputs"] = [*self.project.inputs, path.name]
                self.project.save()
            recent.add(path)
            return True
        if copy_project:
            copy_project_files(self.project, path.parent)
        self.doc.save(path)
        recent.add(path)
        return False

    def disk_change(self) -> str | None:
        """The input's text on disk when another program changed it since this session last read or wrote it
        (`""` when the file is gone), else None."""
        try:
            disk = self.input_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return ""
        except (OSError, UnicodeDecodeError):
            return None
        return None if disk == self.doc.saved_text else disk

    def reload_from_disk(self) -> None:
        """The file as it is on disk, as one undo step (Undo brings back what was here)."""
        self.doc.revert()

    def keep_mine(self, disk: str) -> None:
        """Keep the text here: it now differs from the file (`disk`), so it is unsaved until the next Save."""
        self.doc.saved_text = disk
        self.doc.keep_recovery()

    def require_saved(self) -> None:
        """Runs start from the input on disk: never from something other than what the user sees."""
        if self.doc.dirty:
            raise UnsavedChanges(f"{self.input_path.name} has unsaved changes: save it first")

    # The case tree

    def zones(self) -> list[dict[str, Any]]:
        """Boundary zones: from the check (which knows the mesh), else from the input."""
        known: dict[str, dict[str, Any]] = {}
        if self.structure:
            for b in self.structure.boundaries:
                known[b["zone"]] = {"zone": b["zone"], "condition": b.get("condition", ""), "faces": b.get("faces")}
            for r in self.structure.regions:
                if r.get("of_mesh") and r["name"] != "domain" and r.get("dimension") == (self.structure.dim or 3) - 1:
                    known.setdefault(r["name"], {"zone": r["name"], "condition": "", "faces": r.get("cells")})
        # Zones without a condition, which the check names also when the setup stops on them
        for u in (self.report.data.get("unassigned") or []) if self.report else []:
            if isinstance(u, dict) and "zone" in u:
                known.setdefault(str(u["zone"]), {"zone": str(u["zone"]), "condition": "", "faces": u.get("faces")})
        for el in self.doc.elements("boundaries"):
            entry = known.setdefault(el.label, {"zone": el.label, "condition": el.kind, "faces": None})
            entry["condition"] = entry["condition"] or el.kind
            entry["index"] = el.index
        return list(known.values())

    def tree(self) -> list[dict[str, Any]]:
        counts: dict[str, list[int]] = {}
        for d in self.diagnostics:
            at = self.node_of(d)
            if at is None:
                continue
            c = counts.setdefault(at, [0, 0])
            c[0 if d.severity == "error" else 1] += d.severity in ("error", "warning")
            if at.startswith(("zone:", "el:")):
                parent = (
                    "section:boundaries"
                    if at.startswith("zone:")
                    else f"section:{self.section_of(at[3:].split('[')[0])}"
                )
                pc = counts.setdefault(parent, [0, 0])
                pc[0 if d.severity == "error" else 1] += 1

        def node(
            nid: str, label: str, value: str, depth: int, kind: str, path: str | None, children: int = 0
        ) -> dict[str, Any]:
            e, w = counts.get(nid, [0, 0])
            return {
                "id": nid,
                "label": label,
                "value": value,
                "depth": depth,
                "kind": kind,
                "path": path,
                "errors": e,
                "warnings": w,
                "children": children,
            }

        data = self.doc.data
        out: list[dict[str, Any]] = []
        tops = {k for k in (*self.catalog, *self.general) if "." not in k}
        listed = {t for _, _, tables in SECTIONS for t in tables} | NOT_SECTIONS
        groups: list[tuple[str, list[tuple[str, str, tuple[str, ...]]]]] = [
            (g, [sec for sec in secs if sec[0] in CORE_SECTIONS or any(t in tops or t in data for t in sec[2])])
            for g, secs in GROUPS
        ]
        # Every section the catalogs know, set or not: nothing is reachable only by typing TOML.
        extra = [t for t in data if t not in listed and isinstance(data[t], (dict, list))]
        extra += sorted(
            k for k in tops if k not in listed and k not in extra and not isinstance(data.get(k), (str, int, float))
        )
        groups.append((OTHER_GROUP, [(t, t, (t,)) for t in extra]))
        for group, sections in groups:
            for n, (sid, title, tables) in enumerate(sections):
                kids: list[dict[str, Any]] = []
                if sid == "boundaries":
                    for z in self.zones():
                        zid = z["zone"]
                        path = f'boundaries[name = "{zid}"]' if "index" in z else None
                        kids.append(node(f"zone:{zid}", zid, z["condition"] or "no condition", 1, "zone", path))
                    summary = str(len(kids))
                elif sid == "regions":
                    kids = self._region_nodes(node)
                    summary = str(len(kids))
                else:
                    for t in tables:
                        for el in self.doc.elements(t):
                            label = el.label.rstrip("/").rsplit("/", 1)[-1]
                            value = el.kind or (t if len(tables) > 1 else "")
                            kids.append(node(f"el:{t}[{el.index}]", label, value, 1, "element", f"{t}[{el.index}]"))
                    summary = _summary(data, tables, len(kids))
                present = any(t in data for t in tables) or bool(kids)
                head = node(
                    f"section:{sid}",
                    title,
                    summary if present else "",
                    0,
                    "section",
                    tables[0] if tables[0] in data and not isinstance(data[tables[0]], list) else None,
                    len(kids),
                )
                head.update(group=group, group_head=n == 0, present=present)
                if not kids and sid != "boundaries" and any(self.is_array(t) or self.is_named(t) for t in tables):
                    head["value"] = head["value"] or "none"  # a list with no entries: none, not unset
                if all(t in FEATURES for t in tables):  # a section with a list (Sources) has no one switch
                    head["feature"] = "on" if any(self._feature_on(t) for t in tables) else "off"
                    twin = next((w for t in tables if (w := self._feature_twin(t))), None)
                    if twin:
                        head["value"] = twin[0]
                out.append(head)
                for kid in kids:
                    kid.update(group=group, parent=head["id"], present=True)
                out.extend(kids)
        return out

    def _region_nodes(self, node: Any) -> list[dict[str, Any]]:
        """The named regions, the inline ones wherever a feature uses one, and the mesh's own."""
        kids = []
        seen = set()
        for e in setup_regions.regions(self.doc):
            kind = e.value.get("type", "") if isinstance(e.value, dict) else "name"
            kids.append(node(f"region:{e.path}", e.label, kind or "inline", 1, "region", e.path))
            seen.add(e.path)
        for r in self.structure.regions if self.structure else []:
            name = r["name"]
            if r.get("of_mesh"):
                kids.append(node(f"region:{name}", name, "mesh" if name == "domain" else "zone", 1, "region", None))
            elif canonical(self.doc, name) not in seen and f"regions.{name}" not in seen:
                kids.append(node(f"region:{name}", label_of(name), "check", 1, "region", None))
        return kids

    # Properties of the selected node

    def properties(self, node_id: str) -> dict[str, Any]:
        kind, _, ident = node_id.partition(":")
        groups: list[Group] = []
        title, subtitle, path = ident, "", None
        if kind == "section":
            sid = ident
            tables = next((t for s, _, t in SECTIONS if s == sid), (sid,))
            title = next((name for s, name, _ in SECTIONS if s == sid), sid)
            for t in tables:
                if self.is_array(t):
                    groups.append(self._entries_group(t))
                elif self.is_named(t):
                    groups.append(self._named_group(t))
                else:
                    groups += self._table_groups(t, f"[{t}]")
            if sid == "boundaries":
                groups.insert(
                    0,
                    Group(
                        "Zones",
                        [
                            Row(
                                f"zone:{z['zone']}",
                                "",
                                f"{z['zone']} \u00b7 {z['condition'] or 'no condition'}",
                                True,
                                readonly=True,
                            )
                            for z in self.zones()
                        ],
                        note="from check",
                    ),
                )
                groups = [g for g in groups if g.id != "boundaries"]
            if sid == "regions":
                self._other_regions(groups)
            if sid == "physics" and self.gas_models:
                for g in groups:
                    g.rows = [r for r in g.rows if r.path != "physics.gas"]
                groups.insert(0, self._gas_model_group())
            path = tables[0]
        elif kind == "zone":
            groups, path = self._zone_groups(ident)
            title, subtitle = ident, "boundary zone"
        elif kind == "el":
            path = ident
            el = self.doc.get(path) or {}
            title = str(el.get("name") or el.get("zone") or el.get("prefix") or ident)
            subtitle = ident
            groups = self._table_groups(path, f"[[{path.split('[')[0]}]] {path[path.index('[') :]}")
            if not groups or groups[0].id != path:
                groups.insert(0, Group(f"[[{path.split('[')[0]}]] {path[path.index('[') :]}", [], id=path))
            groups[0].entry = path  # the entry shown can be duplicated and deleted where it is shown
        elif kind == "region":
            groups, path = self._region_groups(ident)
            title, subtitle = label_of(ident.removeprefix("regions.")), ident
        self._feature_switches(groups)
        for g in groups:
            if g.id and g.id != g.title and isinstance(self.doc.get(g.id.split("#")[0]), dict):
                d = self.diagnostic_for(g.id.split("#")[0])
                if d:
                    g.error, g.severity = f"{d.code}: {d.message}", d.severity
            try:
                info = self.info(g.id) if g.id and g.id != g.title else None
            except (KeyError, ValueError):
                info = None
            if info is not None and (info.description or info.when or info.docs):
                g.help = {
                    "path": self.catalog_key(g.id),
                    "description": catalog_text(info.description),
                    "description_html": catalog_html(info.description),
                    "when": info.when,
                    "reference": site_url(info.docs) if info.docs else "",
                }
        line = self.doc.line_of(path) if path else None
        return {
            "id": node_id,
            "title": title,
            "subtitle": subtitle,
            "path": path,
            "line": line,
            "groups": [g.to_dict() for g in groups],
        }

    def _row(self, path: str, value: Any, set_: bool) -> Row:
        info = self.info(path)
        leaf = str(parse_path(path)[-1])
        row = Row(path=path, label=leaf, value=display_value(value) if set_ else "", set=set_)
        dim = self.case_dim
        preset = self._preset_for(path)
        effective = preset.effective.get(self.catalog_key(path)) if preset and "[" not in path else None
        if info:
            row.type, row.widget, row.unit, row.options = info.type, info.widget, info.unit, info.values
            row.models = {v: {"url": m.url, "tip": m.tip(v), "cite": m.cite} for v, m in info.models.items()}
            row.notes = {v: {"summary": n.summary, "cost": n.cost, "why": n.why} for v, n in info.value_notes.items()}
            row.required = self.required(path)
            if row.required and not set_:
                row.missing = REQUIRED_NOTES.get(self.catalog_key(path), REQUIRED_NOTE)
            default = bare_literal(info.default_for(dim))
            if not set_ and not row.required:
                row.unset = choices.unset_meaning(default, info.description, info.unset)
            if not set_ and default is not None and not row.unset:
                row.placeholder = default
            if not self.applies(path):
                row.other_dim = self._dims_text(path)
            row.help = {
                "path": self.catalog_key(path),
                "type": info.type or "",
                "default": info.default_for(dim) or "",
                "required": row.required,
                "units": info.dimension or "",
                "values": ", ".join(info.values),
                "dims": self._dims_text(path) if info.dims and set(info.dims) != {2, 3} else "",
                "description": catalog_text(info.description),
                "description_html": catalog_html(info.description),
                "reference": site_url(info.docs) if info.docs else "",
                "when": info.when,
                "unset": row.unset.removeprefix("not set: ") if row.unset != "not set" else "",
                "notes": [f"{v}: {n.summary}" for v, n in info.value_notes.items() if n.summary],
            }
            variables = info.variables_for(dim)
            if variables is not None:
                row.expression = {"variables": variables, "of": expression_of(variables)}
                row.help = {**row.help, "expression": row.expression["of"], "guide": EXPRESSIONS_GUIDE}
        elif isinstance(value, (dict, list)):
            row.widget = "toml"
        if not row.help:
            row.help = {
                "path": self.catalog_key(path),
                "type": "",
                "default": "",
                "units": "",
                "values": "",
                "dims": "",
                "description": "",
                "description_html": "",
                "when": "",
                "unset": "",
                "notes": [],
                "required": False,
                "reference": "",
                "uncataloged": True,
            }
        if preset:
            row.origin = preset.origin(self.catalog_key(path))
            if effective is not None and not set_:
                row.placeholder = display_value(effective)
            if row.origin:
                fill = preset.fills.get(preset.active or "", {}).get(self.catalog_key(path))
                row.help = {**row.help, "preset": f"{preset.active}: {display_value(fill)}" if fill is not None else ""}
        form = self.form(path)
        if form and not (self.reference(path) and not isinstance(value, (dict, list))):
            row.type, row.widget = form, "toml"
            row.placeholder = row.placeholder or FORM_PLACEHOLDERS[form]
        if info and info.dimension and row.widget in ("number", "text") and not isinstance(value, (list, dict)):
            f = field_of(
                value if set_ else None,
                info.dimension,
                self.nondimensional,
                self.preferred_units,
                self.shown_units.get(path, ""),
            )
            found = dimension_of(info.dimension)
            if f is not None and f.expression and row.expression and found:
                # an expression is in SI: the unit shows, without a selector to convert it
                si = "" if self.nondimensional else si_unit(found[1])
                row.widget, row.number, row.unit_choice, row.unit_options = "quantity", f.number, si, []
                row.unit = ""
            elif f is not None and not f.expression:
                row.widget, row.number, row.unit_choice, row.unit_options = "quantity", f.number, f.unit, f.choices
                row.unit = "" if self.nondimensional else row.unit
                if not set_:
                    row.number = ""
                    row.placeholder = _in_unit(row.placeholder, info.dimension, f.unit)
            if f is not None and f.error:
                row.error, row.severity = f.error, "error"
        if self.nondimensional:
            row.unit = ""
        key = self.catalog_key(path)
        if (fixed := region_form(key, unit_keys.FIXED)) in unit_keys.FIXED:
            row.unit = unit_keys.FIXED[fixed]
        row.unit_unknown = "" if info and info.dimension else unit_keys.UNKNOWN.get(key, "")
        self._choices(row, info, leaf, value if set_ else None)
        if row.unset and (row.placeholder or form or row.widget == "bool"):
            row.unset = ""
        elif row.unset:
            row.placeholder = row.unset
            row.help = {**row.help, "default": ""}  # no value: what leaving it out means is the help's
        fields = self.field_catalog(path)
        if fields is not None and (not set_ or (isinstance(value, list) and all(isinstance(v, str) for v in value))):
            row.widget = "fields"
            row.fields = [
                {"name": e, "problem": fields.problem(e), "covers": ", ".join(fields.covered(e))}
                for e in (value if set_ else [])
            ]
        vec = vector_of(
            region_form(self.catalog_key(path), SHAPED),
            value if set_ else None,
            self.case_dim or 0,
            bool(info and info.type == "array" and info.dimension),
        )
        if vec is not None and row.widget not in ("fields", "pick"):
            values = [display_value(v) for v in value] if set_ and isinstance(value, list) else [""] * len(vec.labels)
            placeholders = _components(row.placeholder, len(vec.labels))
            shown = None if vec.integer else self._vector_unit(path, info)
            if shown and info is not None:
                if set_ and isinstance(value, list):
                    values = [self._shown(v, info, shown[0]) for v in value]
                placeholders = [_in_unit(p, info.dimension or "", shown[0]) for p in placeholders]
                row.unit = ""
            row.widget = "vector"
            row.vector = {
                "unit": shown[0] if shown else "",
                "units": shown[1] if shown else [],
                "labels": list(vec.labels),
                "values": values,
                "placeholders": placeholders,
                "errors": [""] * len(vec.labels),
            }
        labels = point_list_of(region_form(self.catalog_key(path), SHAPED), value if set_ else None, self.case_dim or 0)
        if labels is not None and row.widget not in ("fields", "pick"):
            row.widget = "points"
            shown = self._vector_unit(path, info)
            rows = value if set_ and isinstance(value, list) else []
            row.points = {
                "labels": list(labels),
                "rows": [
                    [self._shown(c, info, shown[0]) if shown and info else display_value(c) for c in p] for p in rows
                ],
                "unit": shown[0] if shown else "",
                "units": shown[1] if shown else [],
            }
            if shown:
                row.unit = ""
        if row.widget == "checks":
            self._checks(row, value if set_ else [])
        d = self.diagnostic_for(path)
        if d:
            row.error, row.severity = f"{d.code}: {d.message}", d.severity
        if path == "physics.table":
            row.table = self.table_info()
        return row

    @staticmethod
    def _checks(row: Row, value: Any) -> None:
        """A set of choices (an array of accepted values): a box per value, on for those the input lists, and the
        entries it lists that the catalog does not, so they can be taken out; any other value stays TOML."""
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            row.widget = "toml"
            return
        listed = set(value)
        row.checks = [{"value": v, "on": v in listed, "unknown": False} for v in row.options]
        row.checks += [{"value": v, "on": True, "unknown": True} for v in dict.fromkeys(value) if v not in row.options]

    def set_choice(self, path: str, choice: str, on: bool) -> None:
        """Turn one value of a set of choices on (after those listed) or off; none left removes the key."""
        value = self.doc.get(path)
        entries = [str(v) for v in value] if isinstance(value, list) else []
        entries = [e for e in entries if e != choice] + ([choice] if on else [])
        self.set_value(path, toml_array(entries) if entries else "")

    def _choices(self, row: Row, info: KeyInfo | None, leaf: str, value: Any) -> None:
        """A dropdown of the names a key refers to (zones, regions, species), true and false for a boolean, the
        file dialog for a file."""
        if self.lists_names(row.path) and (value is None or all(isinstance(v, str) for v in value)):
            listed = self.listed_reference(row.path) or ""
            row.widget, row.options, row.reference = "checks", self.names(listed), listed
            if listed == "regions":
                row.new, row.option_notes = "regions", self._region_notes(row.options)
            return
        if row.widget not in ("text", "number", "bool"):
            return
        if row.widget == "bool" or (info is not None and info.type == "bool"):
            row.widget = "bool"
            return
        if isinstance(value, (dict, list)):
            return
        kind = self.reference(row.path)
        names = self.names(kind) if kind else []
        row.reference = kind if kind in ("regions", "zones") else ""
        if kind == "regions":
            row.widget, row.options, row.free, row.new = "select", names, True, "regions"
            row.option_notes = self._region_notes(names)
        elif names:
            row.widget, row.options, row.free = "select", names, kind != "species"
        elif choices.is_file_key(leaf, info.type if info else None, info.default_value if info else None, value):
            row.file = True

    def new_region_for(self, path: str, bounds: Sequence[float]) -> str:
        """A new named region (a rectangle, a box in 3D) in the middle of the domain, given to the key at `path`,
        or added to those it lists."""
        dim = self.case_dim or 2
        kind = "box" if dim == 3 else "rectangle"
        region = setup_regions.add_region(self.doc, kind, dim, bounds, catalog=self.general)
        name = region.removeprefix("regions.")
        if self.lists_names(path):
            listed = self.doc.get(path)
            self.doc.set(path, [*(listed if isinstance(listed, list) else []), name])
        else:
            self.doc.set(path, name)
        self.doc.commit()
        return name

    def lists_names(self, path: str) -> bool:
        """Whether a key is a list of names of the case's regions or zones (`write_data.regions`, `periodic.zones`),
        not an array of tables (`initialize.regions`) nor the `[regions]` table."""
        segments = parse_path(path)
        if len(segments) < 2 or not self.listed_reference(path):
            return False
        return not (self.is_array(path) or self.is_named(path) or self.is_table(path))

    def states_applicability(self) -> bool:
        """Whether the general catalog says what keys name and when they are read (`references`, `for_types`,
        `with`: Mallard #1843); older ones leave it to the names and descriptions of keys."""
        return any(i.references is not None for i in self.general.values())

    def reference(self, path: str) -> str | None:
        """What a key's value names ("regions", "zones", "species", ...): the catalog's `references`, or for a
        catalog that predates them, what the key's name suggests."""
        info = self.info(path)
        if info is not None and info.references is not None:
            return info.references or None
        if self.states_applicability():
            return None
        return choices.reference(str(parse_path(path)[-1]))

    def listed_reference(self, path: str) -> str | None:
        """What the names a key lists name (`write_data.regions`, `periodic.zones`): "zones", "regions" or
        "species"; None for other keys."""
        info = self.info(path)
        if info is not None and info.references is not None:
            return info.references if info.type == "array" and info.references in LISTED else None
        if self.states_applicability():
            return None
        return choices.listed_reference(str(parse_path(path)[-1]))

    def _region_notes(self, names: list[str]) -> dict[str, str]:
        named = self.doc.get("regions")
        named = named if isinstance(named, dict) else {}
        return {n: setup_regions.summary(named[n]) if n in named else "of the mesh" for n in names}

    def names(self, kind: str) -> list[str]:
        """The names defined in the case of a kind: its zones, its regions (named and the mesh's), the species of
        its mechanism."""
        if kind == "zones":
            return [z["zone"] for z in self.zones()]
        if kind == "regions":
            named = self.doc.get("regions")
            out = list(named) if isinstance(named, dict) else []
            mesh = [str(r["name"]) for r in (self.structure.regions if self.structure else [])]
            out += [n for n in mesh if n not in out and "[" not in n]  # not inline regions, which have no name
            return out
        if kind == "species":
            return list(self.species.names) if self.species else []
        return []

    def _composition_row(self, path: str, value: dict[str, Any]) -> Row | None:
        """One editor for a table's X and Y (Mallard takes exactly one), or None when one is not a table of
        species (left as their own rows)."""
        given = {b: value[b] for b in choices.BASES if b in value}
        if any(not isinstance(v, dict) for v in given.values()):
            return None
        basis = next(iter(given), None) or self.comp_basis.get(path, "X")
        fractions = given.get(basis, {})
        species = self.names("species")
        known = set(species)
        s = choices.total(fractions)
        key = f"{path}.{basis}"
        row = self._row(key, fractions if given else None, bool(given))
        row.label, row.widget, row.value, row.placeholder = "composition", "composition", "", ""
        row.comp = {
            "table": path,
            "basis": basis,
            "entries": [
                {
                    "species": k,
                    "value": display_value(v),
                    "unknown": bool(species) and k not in known,
                    "number": choices.number(v) is not None,
                }
                for k, v in fractions.items()
            ],
            "sum": "" if s is None else f"{s:.6g}",
            "normal": s is not None and abs(s - 1.0) < 1e-9,
            "species": [k for k in species if k not in fractions],
            "species_error": self.species_error,
            "convertible": bool(fractions) and choices.converted(fractions, "Y", self._molar_masses()) is not None,
        }
        if len(given) == 2:
            row.error, row.severity = f"{path}: give the composition as exactly one of X and Y, not both", "error"
        unknown = [e["species"] for e in row.comp["entries"] if e["unknown"]]
        if unknown and not row.error:
            row.error = f"the mechanism has no species {', '.join(unknown)}"
            row.severity = "error"
        row.help = {**row.help, "path": f"{self.catalog_key(path)}.X | .Y", "type": "composition",
                    "description": "mole (X) or mass (Y) fractions by species; Mallard normalizes them"}  # fmt: skip
        return row

    def _molar_masses(self) -> dict[str, float]:
        return self.species.molar_masses if self.species else {}

    def _table_groups(self, path: str, title: str, depth: int = 0) -> list[Group]:
        """A table's groups: its keys, every one the catalogs know whether the input sets it or not, then each
        table under it (collapsed while it sets nothing), each array of tables under it with its entries, and each
        named table with its names."""
        value = self.doc.get(path)
        if not isinstance(value, dict):
            value = {}
        leaves = [k for k in self.children(path) if not k.startswith("<")]
        leaves += [k for k in value if k not in leaves]
        leaves.sort(key=lambda k: LEAD.index(k) if k in LEAD else len(LEAD))
        rows: list[Row] = []
        nested: list[Group] = []
        comp = self._composition_row(path, value) if all(b in leaves for b in choices.BASES) else None
        reads = self.reads(path)
        for k in leaves:
            sub = f"{path}.{k}"
            if reads is not None and k not in reads:
                if k in value:
                    row = self._row(sub, value[k], True)
                    kind = value.get("type")
                    row.error = row.error or (
                        f"{f'a {kind} entry' if kind else 'this entry'} does not read {k} "
                        "(mallard check reports it unused): Reset removes it"
                    )
                    row.severity = row.severity or "warning"
                    rows.append(row)
                continue
            if comp is not None and k in choices.BASES:
                if comp not in rows:
                    rows.append(comp)
                continue
            named = self.reference(sub) and not isinstance(value.get(k), (dict, list))  # a name: one row
            nests = not named and (self.is_array(sub) or self.is_named(sub) or self.is_table(sub))
            if not nests or not self.applies(sub):  # a table keeps its group, its switch saying why
                if key_row := self._key_row(sub, value):
                    rows.append(key_row)
            elif self.is_array(sub):
                nested += self._entries_groups(sub, depth + 1)
            elif self.is_named(sub):
                nested.append(self._named_group(sub, depth + 1))
            elif self.is_table(sub):
                nested += self._table_groups(sub, format_path(parse_path(sub)[-1:]), depth + 1)
        missing = {r.path for r in rows}
        rows += [r for r in self._missing_rows(path, value) if r.path not in missing]
        rows, nested = self._alternatives(path, rows, nested)
        rows = self._more_options(path, rows)
        keys = [r for r in rows if r.widget != "oneof"]
        note = f"{sum(r.set for r in keys)} of {len(keys)} options set" if keys else ""
        own = Group(title, rows, note=note, id=path, depth=depth, collapsed=depth > 0 and not value)
        return [own, *nested] if rows or not nested else nested

    def _key_row(self, path: str, table: dict[str, Any]) -> Row | None:
        """A key's row in its table, where the case's dimension and the table's values read it (`applies`,
        `irrelevant`); where they do not, None, or while the table sets it a row saying so."""
        k = str(parse_path(path)[-1])
        if not self.applies(path):  # only another dimension reads it
            if k not in table:
                return None
            row = self._row(path, table[k], True)
            row.readonly, row.widget = True, "text"
            row.other_dim = row.other_dim or self._dims_text(path)
            row.error = f"a {self.case_dim}D case does not read {k} (mallard check reports it unused): Reset removes it"
            row.severity = row.severity or "warning"
            return row
        why = self.irrelevant(path)
        if why and k not in table:
            return None
        row = self._row(path, table.get(k), k in table)
        if why:
            row.unread = why
            row.error = row.error or f"{k} does not apply here ({why}); Reset removes it"
            row.severity = row.severity or "warning"
        return row

    def essential(self, row: Row) -> bool:
        """Whether an entry's key shows before "More options": one it requires, sets or is in error on, its name,
        type or model, one its type reads alone (`typed`), or ESSENTIAL_FALLBACK's."""
        if row.required or row.set or row.error or row.missing or row.label in LEAD:
            return True
        key = self.catalog_key(row.path)
        table, _, leaf = key.rpartition(".")
        return leaf in ESSENTIAL_FALLBACK.get(table, ()) or self.typed(key)

    def typed(self, key: str) -> bool:
        """Whether the catalog says only some values of its table's `type` read a key (`for_types`, `when`, or its
        description's "(`a`, `b`) ...")."""
        info = self.general.get(key) or self.catalog.get(key)
        if info is None:
            return False
        if WHEN_TYPE.match(info.when or ""):
            return True
        m = FOR_VALUES.match(info.description)
        kind = self.general.get(key.rpartition(".")[0] + ".type") or self.catalog.get(key.rpartition(".")[0] + ".type")
        values = set(kind.values) if kind else set()
        return bool(m and values & set(re.findall(r"`([^`]+)`", m.group("list"))))

    def _more_options(self, path: str, rows: list[Row]) -> list[Row]:
        """An entry's rows, its essential ones first; the others marked `more`, for "More options" (when there are
        at least MORE_AT_LEAST). A choice between keys goes with its chosen keys."""
        segments = parse_path(path)
        entry = bool(segments) and isinstance(segments[-1], int)
        if not entry and len(segments) > 1 and not str(segments[-1]).startswith("<"):
            entry = self.is_named(format_path(segments[:-1]))
        if not entry:
            return rows
        units: list[list[Row]] = []
        for r in rows:  # a selector and the rows of its chosen branch, which follow it, are one unit
            if units and units[-1][0].widget == "oneof" and r.path in units[-1][0].oneof.get("keys", ()):
                units[-1].append(r)
            else:
                units.append([r])
        keep = [u for u in units if any(self.essential(r) for r in u if r.widget != "oneof")]
        more = [u for u in units if not any(self.essential(r) for r in u if r.widget != "oneof")]
        if sum(len(u) for u in more) < MORE_AT_LEAST:
            return rows
        for u in more:
            for r in u:
                r.more = True
        return [r for u in keep + more for r in u]

    def irrelevant(self, path: str) -> str:
        """Why a key does not apply with the values its table has chosen, or "" when it does: the one test every
        page's keys pass (`_table_groups`). From the catalog: the keys of the entry it needs (`with`), the types
        that read it (`when`, or its description's "(`a`, `b`) ..." and "Instead of `type`"), what the case's
        catalog and gas model do not read, and APPLIES_FALLBACK for a catalog without `with`. A type in its
        `for_types` is known to read it, whatever the description says."""
        segments = parse_path(path)
        if len(segments) < 2:
            return ""
        table = self.doc.get(format_path(segments[:-1]))
        table = table if isinstance(table, dict) else {}
        key = self.catalog_key(path)
        info = self.general.get(key) or self.catalog.get(key)
        kind = table.get("type")
        stated = self.states_applicability()
        # `for_types` is where a key is known to apply: it shows a key the guesses below would hide, never hides one
        known = info is not None and (kind if isinstance(kind, str) else "") in info.for_types
        if info is not None:
            if info.read_with and not any(meets(table, k, v) for k, v in info.read_with):
                return "read with " + " or ".join(f"{k} = {v}" if v else k for k, v in info.read_with)
            if m := WHEN_READS.match(info.when or ""):
                names = m.group("list").split(" or ")
                read = r"\b(?:" + "|".join(map(re.escape, names)) + r")\b"
                if not any(re.search(read, v) for v in strings(table)):
                    return f"read when an expression of the entry reads {' or '.join(names)}"
        if info is not None and not known:
            types: list[str] = []
            if m := WHEN_TYPE.match(info.when or ""):
                types = re.findall(r'"([^"]+)"', m.group("list"))
            if not types and (m := FOR_VALUES.match(info.description)):
                listed = re.findall(r"`([^`]+)`", m.group("list"))
                values = set(self._type_values(format_path(segments[:-1])))
                if values and set(listed) & values:
                    types = [t for t in listed if t != "type"] + ([""] if "without `type`" in m.group("list") else [])
            if types and (kind or "") not in types:
                return f"not read by a {kind} entry" if kind else f"read with type {', '.join(t for t in types if t)}"
            if m := INSTEAD_OF.match(info.description):
                other = m.group("key") or m.group("word")
                if other == "type" and kind:
                    return f"an alternative to type, which is {kind}"
                if other != "type" and other not in table and self.irrelevant(format_path([*segments[:-1], other])):
                    return f"an alternative to {other}, which does not apply"
        fallback = None if known or (stated and info is not None and info.read_with) else APPLIES_FALLBACK.get(key)
        if fallback and not fallback[0](table):
            return fallback[1]
        return self.unread_reason(path)

    def _type_values(self, table: str) -> list[str]:
        cp = self.catalog_key(table)
        info = self.general.get(f"{cp}.type") or self.catalog.get(f"{cp}.type")
        return list(info.values) if info else []

    def unread_reason(self, path: str) -> str:
        """Why the case does not read a key Mallard has for a table, or "" when it does or that cannot be told: the
        case's fresh catalog reads keys of the table, which the input has, but not this one. Keys of another type
        of a typed table are left out instead (`reads`)."""
        model = self._model_unread(path)
        if model:
            return model
        if not self.case_catalog or self.catalog_stale:
            return ""
        segments = parse_path(path)
        parent = format_path(segments[:-1])
        if len(segments) < 2 or not isinstance(self.doc.get(parent), dict):
            return ""
        table, key = self.catalog_key(parent), self.catalog_key(path)
        if key in self.catalog or table in self.typed_paths() or key not in self.general:
            return ""
        if not any(k.rpartition(".")[0] == table for k in self.catalog):
            return ""
        when = self.general[key].when
        return f"not read in this case; applies {when}" if when else "not read with this case's settings"

    def _model_unread(self, path: str) -> str:
        """Why the case's gas model does not read a key, from Mallard's listing: a key it removes, or one of a
        table it removes (`[chemistry]` with a flamelet table), but for those it or its twin sets."""
        data = self.gas_models or {}
        models = {m.get("name"): m for m in data.get("models") or [] if isinstance(m, dict)}
        model = models.get(data.get("current"))
        if not model:
            return ""
        key = self.catalog_key(path)
        twin = models.get(self._chemistry_twins().get(model["name"], ("", "", ""))[1]) or {}
        if key in (model.get("sets") or {}) or key in (twin.get("sets") or {}):
            return ""
        for gone in model.get("removes") or []:
            if key.startswith(gone + ".") or (key == gone and not self.is_table(path)):
                return f"not read with {model.get('title') or model['name']}"
        return ""

    def alternatives(self, table: str) -> tuple[choices.Branches, ...]:
        """A table's sets of keys Mallard takes one of."""
        cp = self.catalog_key(table)
        info = self.general.get(cp) or self.catalog.get(cp)
        return choices.alternatives(cp, info.alternatives if info else None)

    def _alternatives(self, path: str, rows: list[Row], nested: list[Group]) -> tuple[list[Row], list[Group]]:
        """Keys Mallard takes one of (`cfl` or `dt`): a selector naming each by its keys, in place of the first of
        them, and after it only the chosen one's rows; the others' rows and tables are left out, but for a key set
        there, a conflict to clear."""
        value = self.doc.get(path)
        value = value if isinstance(value, dict) else {}

        def leaf(p: str) -> str:
            rest = p[len(path) + 1 :] if p.startswith(path + ".") else ""
            return str(parse_path(rest)[0]) if rest else ""

        for n, branches in enumerate(self.alternatives(path)):
            parts = [[r for r in rows if r.path and leaf(r.path) in keys] for keys in branches]
            tables = [[g for g in nested if leaf(g.id.split("#")[0]) in keys] for keys in branches]
            present = [i for i in range(len(branches)) if parts[i] or tables[i]]
            if len(present) < 2:
                continue
            set_in = [i for i in present if any(k in value for k in branches[i])]
            pick = self.oneof_pick.get((path, n))
            if pick in present and (pick in set_in or not set_in):
                active = pick
            elif set_in:
                active = set_in[0]
            else:
                active = next((i for i in present if any(r.placeholder and not r.unset for r in parts[i])), present[0])
            selector = Row("", "", choices.branch_label(branches[active]), True, widget="oneof")
            selector.oneof = {
                "table": path,
                "n": n,
                "labels": [choices.branch_label(branches[i]) for i in present],
                "branches": present,
                "active": active,
                "conflict": [f"{path}.{k}" for i in set_in if i != active for k in branches[i] if k in value],
                "clear": [f"{path}.{k}" for k in branches[active] if k in value],
            }
            others = [i for i in present if i != active]
            gone = {id(r) for i in others for r in parts[i] if leaf(r.path) not in value}
            gone_tables = {g.id for i in others for g in tables[i] if leaf(g.id.split("#")[0]) not in value}
            mine = {id(r) for p in parts for r in p}
            at = next((j for j, r in enumerate(rows) if id(r) in mine), len(rows))
            rest = [r for r in rows if id(r) not in mine]
            kept = [r for i in (active, *others) for r in parts[i] if id(r) not in gone]
            selector.oneof["keys"] = [r.path for r in kept]
            rows = [*rest[:at], selector, *kept, *rest[at:]]
            nested = [
                g for g in nested if not any(g.id == t or g.id.startswith((t + ".", t + "[")) for t in gone_tables)
            ]
        return rows, nested

    def pick_alternative(self, table: str, n: int, branch: int, clear: bool = False) -> bool:
        """Use another of a table's alternatives; False, changing nothing, while the one in use sets keys and
        `clear` is not given (they are cleared with it, as one undo step)."""
        branches = self.alternatives(table)
        if not 0 <= n < len(branches) or not 0 <= branch < len(branches[n]):
            return False
        value = self.doc.get(table)
        value = value if isinstance(value, dict) else {}
        others = [k for b, keys in enumerate(branches[n]) if b != branch for k in keys if k in value]
        if others and not clear:
            return False
        for k in others:
            self.doc.delete(f"{table}.{k}")
        if others:
            self.doc.commit()
        self.oneof_pick[(table, n)] = branch
        return True

    def applies(self, path: str) -> bool:
        """Whether the case's dimension reads a key. The general catalog's `dims` are the dimensions its inputs
        read a key in, so a dimension none of them covers may read it still (2D reads `forces.zone`, dims [3]):
        the case's own catalog overrides them where it read the key typed (a type, default or `required`), not
        merely listed it (`write_data.boundary` in 2D: no type, and check reports it unused)."""
        info = self.info(path)
        if info is None or info.applies_in(self.case_dim):
            return True
        case = self.catalog.get(self.catalog_key(path)) if self.case_catalog else None
        return case is not None and bool(case.type or case.default is not None or case.required or case.unset)

    def _dims_text(self, path: str) -> str:
        info = self.info(path)
        return " & ".join(f"{d}D" for d in info.dims) + " only" if info and info.dims else ""

    def _entries_group(self, array: str, depth: int = 0) -> Group:
        """An array of tables as links to its entries, each of which can be duplicated or deleted; and Add."""
        rows = [
            Row(
                f"{array}[{el.index}]",
                "",
                f"{el.label}" + (f" · {el.kind}" if el.kind else ""),
                True,
                readonly=True,
                entry=f"{array}[{el.index}]",
            )
            for el in self.doc.elements(array)
        ]
        n = len(rows)
        return Group(
            f"[[{array}]]",
            rows,
            note=f"entries {n}" if n else "none yet",
            id=array,
            depth=depth,
            add=self._add_spec(array),
        )

    def _entries_groups(self, array: str, depth: int) -> list[Group]:
        """An array of tables inside a table: each entry's keys in place, under a heading that adds entries."""
        title, empty = ENTRY_HEADS.get(self.catalog_key(array), (f"[[{format_path(parse_path(array)[-1:])}]]", ""))
        head = Group(title, [], id=array, depth=depth, add=self._add_spec(array), empty=empty)
        entries = self.doc.get(array) or []
        out = [head]
        for i, el in enumerate(entries if isinstance(entries, list) else []):
            if not isinstance(el, dict):
                continue
            label = next((str(el[k]) for k in ("name", "type") if k in el), "")
            groups = self._table_groups(f"{array}[{i}]", f"[{i}] {label}".strip(), depth + 1)
            if groups:
                groups[0].entry = f"{array}[{i}]"
                groups[0].collapsed = False
            out += groups
        head.note = f"entries {len(entries)}" if entries else "none yet"
        return out

    def _other_regions(self, groups: list[Group]) -> None:
        """The regions the tree lists besides `[regions]`'s names (inline ones where a feature uses one, the
        mesh's own) as links in the `[regions]` group: the case has them though `[regions]` is empty."""
        head = next((g for g in groups if g.id == "regions"), None)
        if head is None:
            return
        named = {r.path for r in head.rows}
        kids = self._region_nodes(lambda nid, label, value, *_a, **_k: (nid, label, value))
        head.rows += [
            Row(nid, "", f"{label} \u00b7 {value}", True, readonly=True)
            for nid, label, value in kids
            if nid.removeprefix("region:") not in named
        ]
        if head.rows:
            head.note = f"regions {len(head.rows)}"

    def _named_group(self, table: str, depth: int = 0) -> Group:
        """A table of named entries (`[regions]`): links to each name, and Add."""
        value = self.doc.get(table)
        names = list(value) if isinstance(value, dict) else []
        rows = []
        for n in names:
            path = format_path([*parse_path(table), n])
            if isinstance(value[n], dict):
                rows.append(Row(path, "", n, True, readonly=True, entry=path))
            else:
                row = self._row(path, value[n], True)
                row.entry = path
                rows.append(row)
        return Group(
            f"[{table}]" if depth == 0 else format_path(parse_path(table)[-1:]),
            rows,
            note=f"entries {len(names)}" if names else "none yet",
            id=table,
            depth=depth,
            add=self._add_spec(table),
        )

    def _add_spec(self, table: str) -> dict[str, Any]:
        """What Add offers for an array or named table: its entries' `type` values, from the catalog."""
        if not self.applies(table):
            return {"path": "", "types": []}
        key = f"{self.catalog_key(table)}{'.<name>' if self.is_named(table) else ''}.type"
        entries = key.removesuffix(".type")
        if setup_regions.states_shapes(self.general, entries):  # only types the case's build can start
            return {"path": table, "types": setup_regions.offered_types(self.general, entries, self.case_dim or 2)}
        info = self.catalog.get(key) or self.general.get(key)
        return {"path": table, "types": list(info.values) if info else []}

    def _missing_rows(self, path: str, value: dict[str, Any]) -> list[Row]:
        """Keys a diagnostic names in this table that the input does not set (a missing required key)."""
        try:
            base = self.doc.resolve(path)
        except (KeyError, ValueError):
            return []
        rows = []
        for d in self.diagnostics:
            if not d.key:
                continue
            try:
                got = self.doc.resolve(d.key)
            except (KeyError, ValueError):
                continue
            if len(got) == len(base) + 1 and got[: len(base)] == base and got[-1] not in value:
                row = self._row(f"{path}.{got[-1]}", None, False)
                row.error, row.severity = f"{d.code}: {d.message}", d.severity
                rows.append(row)
        return rows

    def _is_leaf_table(self, path: str) -> bool:
        """An inline table the catalog declares as one value (a region, a reference state); a table with a
        `form` is read key by key, so its keys are rows of their own."""
        info = self.catalog.get(self.catalog_key(path))
        return info is not None and info.type == "table" and not self.form(path)

    # Presets, as Mallard resolves them

    def preset_keys(self) -> list[str]:
        """The catalogs' preset keys: any key named `preset` that takes values (`numerics.preset`)."""
        out = []
        for k in sorted({*self.catalog, *self.general}):
            if k.rsplit(".", 1)[-1] != "preset" or "<" in k:
                continue
            info = self.info(k)
            if info is not None and info.values:
                out.append(k)
        return out

    @property
    def presets_fresh(self) -> bool:
        return bool(self.presets) and self._presets_text == self.doc.text

    def wants_presets(self, node_id: str) -> bool:
        """Whether a node shows keys a preset may fill (its table's section, or a table it fills keys of) and
        they are not resolved for the text as it is."""
        if self.presets_fresh or not self.preset_keys():
            return False
        kind, _, ident = node_id.partition(":")
        if kind != "section":
            return False
        tables = next((t for s, _, t in SECTIONS if s == ident), (ident,))
        heads = {k.split(".", 1)[0] for k in self.preset_keys()}
        filled = {k.split(".", 1)[0] for v in self.presets.values() for f in v.fills.values() for k in f}
        return any(t in heads | filled or t == "run" for t in tables)

    def _scratch_runner(self, run: Callable[[Path], Any]) -> Callable[[str], Any]:
        """`run` on a text written to a hidden scratch input beside the case's (its relative paths hold)."""
        import os
        import threading

        def go(text: str) -> Any:
            path = self.input_path.with_name(
                f".{self.input_path.stem}.scratch-{os.getpid()}-{threading.get_ident()}.toml"
            )
            path.write_text(text, encoding="utf-8")
            try:
                return run(path)
            except SetupError as e:  # named as the user knows it, not by its scratch copy
                raise SetupError(str(e).replace(path.name, self.input_path.name)) from None
            finally:
                path.unlink(missing_ok=True)

        return go

    def refresh_presets(self) -> dict[str, PresetView]:
        """Resolve each preset key's presets for the text as it is (several `mallard input resolve`s)."""
        text = self.doc.text
        logs = [
            self.project.root / str(r.home.get("directory", f"runs/{r.name}")) / "mallard.jsonl"
            for r in self.project.runs()
        ]
        recorded = run_log_presets(logs, self._log_presets)
        resolve = self._scratch_runner(self.mallard.resolve)
        views = {}
        for key in self.preset_keys():
            info = self.info(key)
            views[key] = compute_presets(
                text, key, info.values if info else [], resolve, self._preset_line(key), recorded
            )
        self.presets, self._presets_text = views, text
        return views

    def _preset_line(self, key: str) -> Callable[[str], str | None]:
        """The Preset row of `mallard check` for a text, which sets the case up (the mesh, its partition): once
        per signature (`line_signature`), so an edit of a value reuses the row."""
        check = self._scratch_runner(self.mallard.preset_line)

        def line(text: str) -> str | None:
            sig = (key, line_signature(text, key))
            if sig not in self._preset_lines:
                found = check(text)
                if found is None:  # a case that does not set up now may with another value: not kept
                    return None
                if len(self._preset_lines) >= PRESET_LINES:
                    self._preset_lines.pop(next(iter(self._preset_lines)))
                self._preset_lines[sig] = found
            return self._preset_lines[sig]

        return line

    def _preset_for(self, path: str) -> PresetView | None:
        if not self.presets_fresh:
            return None
        key = self.catalog_key(path)
        for view in self.presets.values():
            if key.startswith(view.table + ".") or key in view.overrides or any(key in f for f in view.fills.values()):
                return view
        return None

    def preset_switch(self, key: str, name: str, keep: bool) -> tuple[list[dict[str, str]], str | None]:
        view = self.presets.get(key)
        if view is None:
            return [], "presets not resolved yet"
        return switch_changes(self.doc.text, view, name, keep, self._scratch_runner(self.mallard.resolve))

    def apply_preset(self, key: str, name: str, keep: bool) -> None:
        """Name a preset in the input; without `keep`, the keys set over the preset go, so it fills them."""
        view = self.presets.get(key)
        if not keep and view is not None:
            for k in view.overrides_for(name):
                if self.doc.has(k):
                    self.doc.delete(k)
        if name:
            self.doc.set(key, name)
        elif self.doc.has(key):
            self.doc.delete(key)
        self.doc.commit()

    def entry_kind(self, table: str) -> tuple[str, str]:
        """What Add calls an entry of `table` in plain words, and what it is in one line: the catalog's first
        sentence (without its asides) where it has a short one, else ENTRY_KINDS'."""
        key = self.catalog_key(table)
        title, blurb = ENTRY_KINDS.get(key, (key.rsplit(".", 1)[-1].replace("_", " ").capitalize(), ""))
        described = [i.description for i in (self.catalog.get(key), self.general.get(key)) if i and i.description]
        first = first_sentence(described[0]) if described else ""
        return title, first if first and (len(first) <= ONE_LINE or not blurb) else blurb

    def new_entry_values(self, array: str) -> dict[str, Any]:
        """Values a new entry starts with for keys it must set that have a sensible choice: NEW_ENTRY_VALUES, and
        the boundary zone of `[[forces]]` when the case has exactly one wall."""
        key = self.catalog_key(array)
        known = set(self.children(array))
        values = {k: v for k, v in NEW_ENTRY_VALUES.get(key, {}).items() if k in known}
        if key == "forces" and "zone" in known:
            walls = [
                b["name"]
                for b in self.doc.get("boundaries") or []
                if isinstance(b, dict) and "name" in b and str(b.get("type", "")).startswith("wall")
            ]
            if len(walls) == 1:
                values["zone"] = walls[0]
        return values

    def add_named_value(self, table: str, name: str, text: str) -> str:
        """An entry of a named table of values (`units = {n_m = "mm"}`) from its name and value as typed."""
        entry = self.entry_type(table) or None
        if not name.strip():
            raise ValueError("Name the entry")
        if not text.strip():
            raise ValueError("Give it a value")
        return self.add_entry(table, values={"name": name.strip(), "value": parse_value(text, entry)})

    def add_entry(self, array: str, type_: str = "", values: dict[str, Any] | None = None) -> str:
        """A new entry of an array of tables or a named table: its `type` when chosen, the `values` given (else
        `new_entry_values`), and a `name` (and `prefix`) the catalog requires made unique. Required keys with no
        sensible value stay unset, flagged where the entry is shown."""
        doc = self.doc
        leaf = str(parse_path(array)[-1])
        if self.entry_type(array) is not None:
            name = str((values or {}).get("name", ""))
            if not name or "value" not in (values or {}):
                raise ValueError(f"[{array}]: a new entry needs a name and a value")
            if name in (doc.get(array) or {}):
                raise ValueError(f"{name}: already set")
            path = format_path([*parse_path(array), name])
            doc.set(path, (values or {})["value"])
            doc.commit()
            return path
        if self.is_named(array):
            names = doc.get(array) or {}
            n = 1
            while f"{type_ or leaf}_{n}" in names:
                n += 1
            path = f"{array}.{type_ or leaf}_{n}"
            start = self.new_entry_values(array) if values is None else values
            doc.set(path, ({"type": type_} if type_ else {}) | start)
            doc.commit()
            return path
        existing = doc.get(array) or []
        taken = {str(e.get(k)) for e in existing if isinstance(e, dict) for k in ("name", "prefix")}
        n = len(existing) + 1
        while f"{leaf}_{n}" in taken or f"./solut/{leaf}_{n}" in taken:
            n += 1
        values = ({"type": type_} if type_ else {}) | (self.new_entry_values(array) if values is None else values)
        for k in self.children(array):
            info = self.info(f"{array}.{k}")
            if info is None or not info.required or info.default is not None or k in values:
                continue
            if k == "name":
                values[k] = f"{leaf}_{n}"
            elif k == "prefix":
                values[k] = f"./solut/{leaf}_{n}"
        path = doc.add_entry(array, values)
        doc.commit()
        return path

    def duplicate_entry(self, path: str) -> str:
        new = self.doc.duplicate_entry(path)
        self.doc.commit()
        return new

    def delete_entry(self, path: str) -> None:
        self.delete_entries([path])

    def delete_entries(self, paths: list[str]) -> None:
        self.doc.delete_entries(paths)
        self.doc.commit()

    def deletable(self, node_id: str) -> str | None:
        """The entry a case-tree node deletes, as its Delete in Properties does: an array element, or a named
        region's table; None for sections, zones, inline regions and the mesh's own."""
        kind, _, ident = node_id.partition(":")
        if kind == "el":
            return ident
        if kind == "region":
            segments = parse_path(ident)
            if (
                len(segments) == 2
                and isinstance(segments[0], str)
                and self.is_named(segments[0])
                and isinstance(self.doc.get(ident), dict)
            ):
                return ident
        return None

    def _gas_model_group(self) -> Group:
        """The gas model as one choice, from Mallard's listing; its keys (`physics.gas`) leave the rows below. A model
        with an inert twin carries it: the choice shows the two as one, reacting or inert."""
        data = self.gas_models or {}
        current = data.get("current")
        options = self.gas_model_options()
        title = next((o["title"] for o in options if o["name"] == current), "matches none")
        twins = self._chemistry_twins()
        for o in options:
            if o["chemistry"] == "reacting":
                o["inert"] = next(i for i in options if i["name"] == twins[o["name"]][1])
        return Group("GAS MODEL", [], note=title, id="gas_model", models={"current": current, "options": options})

    def _table_check(self) -> dict[str, Any] | None:
        """Mallard's check of the flamelet table the input names, once per version of the file."""
        table = self.doc.get("physics.table")
        if self.doc.get("physics.gas") != "flamelet" or not isinstance(table, str) or not table:
            return None
        path = (self.input_path.parent / table).resolve()
        try:
            stamp = (str(path), path.stat().st_mtime)
        except OSError:
            return None
        if stamp not in self._table_reports:
            self._table_reports[stamp] = self.mallard.table_check(path)
        return self._table_reports[stamp]

    def table_info(self) -> dict[str, Any]:
        """The flamelet table as Mallard reads it, in a line, with what it warns of and what the case's check says
        needs another kind of table ("... or use an fpi table"); {} without a table or a build that checks one."""
        r = self.table_report
        if not r:
            return {}
        warnings = [str(w.get("message") or w) if isinstance(w, dict) else str(w) for w in r.get("warnings") or []]
        for d in self.diagnostics:
            if re.search(r"\bfp[iv] table", d.message):  # the case's check asks for another kind of table
                text = re.sub(r"^.*?: line \d+: ", "", d.message)
                warnings.append(re.sub(r"\s*See docs/\S+$", "", text))
        return {"summary": table_summary(r), "refused": not r.get("valid"), "warnings": warnings}

    def gas_model_options(self) -> list[dict[str, Any]]:
        """The gas models of Mallard's listing as the GUI offers them: what each is, the keys it requires that the
        input lacks, what switching to it changes, and whether it is the reacting or inert form of its gas."""
        models = [m for m in (self.gas_models or {}).get("models") or [] if isinstance(m, dict) and m.get("name")]
        twins = self._chemistry_twins()
        return [
            {
                "name": m["name"],
                "title": str(m.get("title") or m["name"]),
                "description": str(m.get("description") or ""),
                "docs": site_url(str(m.get("docs") or "")) if m.get("docs") else "",
                "missing": [k for k in m.get("requires") or [] if not self.doc.has(k)],
                "changes": self._model_changes(m),
                "chemistry": twins.get(m["name"], ("", "", ""))[0],
                "table": self.table_info() if "physics.table" in (m.get("requires") or []) else {},
            }
            for m in models
        ]

    def _chemistry_twins(self) -> dict[str, tuple[str, str, str]]:
        """Models of Mallard's listing that are one gas reacting or inert: model -> ("reacting" or "inert", its
        twin, the switch). Twins require the same keys and set the same but for one switch (`chemistry.enabled`),
        false, unset or true from inert to reacting."""
        models = [m for m in (self.gas_models or {}).get("models") or [] if isinstance(m, dict) and m.get("name")]
        rank = {"false": 0, None: 1, "true": 2}
        out: dict[str, tuple[str, str, str]] = {}
        for i, a in enumerate(models):
            for b in models[i + 1 :]:
                sa, sb = a.get("sets") or {}, b.get("sets") or {}
                differ = [k for k in {**sa, **sb} if sa.get(k) != sb.get(k)]
                if len(differ) != 1 or sorted(a.get("requires") or []) != sorted(b.get("requires") or []):
                    continue
                key = differ[0]
                if sa.get(key) not in rank or sb.get(key) not in rank:
                    continue
                inert, reacting = (a, b) if rank[sa.get(key)] < rank[sb.get(key)] else (b, a)
                out[reacting["name"]] = ("reacting", inert["name"], key)
                out[inert["name"]] = ("inert", reacting["name"], key)
        return out

    def _model_sets(self, model: dict[str, Any]) -> dict[str, str]:
        """The keys a model sets, as the GUI writes them: an inert twin states its switch off."""
        sets = dict(model.get("sets") or {})
        kind, _, key = self._chemistry_twins().get(model.get("name") or "", ("", "", ""))
        if kind == "inert":
            sets.setdefault(key, "false")
        return sets

    def _model_changes(self, model: dict[str, Any]) -> list[str]:
        """What switching to a model does to the input, as Mallard lists its keys: sets, then removes."""
        sets = self._model_sets(model)
        out = [f"{k} = {v}" for k, v in sets.items() if self._literal(k) != v]
        for key in model.get("removes") or []:
            if not self.doc.has(key):
                continue
            value = self.doc.get(key)
            if isinstance(value, dict) and any(k.startswith(key + ".") for k in sets):
                # Removed before the model's keys are set, so only the table's other keys go
                out += [f"remove {key}.{k}" for k in value if f"{key}.{k}" not in sets]
            else:
                out.append(f"remove {key}")
        return out

    def _literal(self, path: str) -> str | None:
        value = self.doc.get(path)
        return None if value is None else tomlkit.item(value).as_string()

    def set_gas_model(self, name: str, files: dict[str, str] | None = None) -> None:
        """Switch the case to a gas model of Mallard's listing: its keys set, the keys it requires given (`files`,
        for those the input lacks), the keys and tables it does not read removed. One step to undo."""
        files = files or {}
        model = next((m for m in (self.gas_models or {}).get("models") or [] if m.get("name") == name), None)
        if model is None:
            raise KeyError(f"no gas model {name}")
        missing = [k for k in model.get("requires") or [] if not self.doc.has(k) and not files.get(k)]
        if missing:
            raise ValueError(f"{model.get('title', name)} needs {', '.join(missing)}")
        sets = self._model_sets(model)
        for key in model.get("removes") or []:
            if not self.doc.has(key):
                continue
            value = self.doc.get(key)
            if isinstance(value, dict) and any(k.startswith(key + ".") for k in sets):
                for k in list(value):  # the table stays where it is, with the model's keys
                    if f"{key}.{k}" not in sets:
                        self.doc.delete(f"{key}.{k}")
            elif isinstance(value, dict):
                self.doc.delete_table(key)
            else:
                self.doc.delete(key)
        for key, literal in sets.items():
            self.doc.set(key, tomllib.loads(f"v = {literal}")["v"])
        for key, value in files.items():
            if key in (model.get("requires") or []):
                self.doc.set(key, value)
        self.doc.commit()
        if self.gas_models is not None:
            self.gas_models = {**self.gas_models, "current": name}

    def _feature_on(self, path: str) -> bool:
        """A feature on: its table in the input and not switched off, or for the switch of a gas model with a
        twin (`[chemistry] enabled`), the case reacting."""
        twin = self._feature_twin(path)
        return twin[0] == "reacting" if twin else is_on(FEATURES[self.catalog_key(path)], self.doc.get(path))

    def _feature_twin(self, path: str) -> tuple[str, str] | None:
        """`_model_twin` of a feature's switch (`[chemistry] enabled`)."""
        f = FEATURES[self.catalog_key(path)]
        return self._model_twin(f"{path}.{f.enabled_key}" if f.enabled_key else "")

    def _model_twin(self, key: str) -> tuple[str, str] | None:
        """For the switch `key` of the case's gas model and its twin: whether the case reacts ("reacting" or
        "inert") and what its other form does; None when the model has no twin switched by that key."""
        data = self.gas_models or {}
        kind, twin, switch = self._chemistry_twins().get(data.get("current") or "", ("", "", ""))
        if not key or switch != key:
            return None
        names = {m.get("name"): m for m in data.get("models") or [] if isinstance(m, dict)}
        here, other = names.get(data.get("current")) or {}, names.get(twin) or {}
        return kind, (
            f"Inert ({here.get('title') or data.get('current')}): {here.get('description') or ''} "
            f"Turn on runs {other.get('title') or twin}."
        )

    def set_reacting(self, reacting: bool) -> None:
        """The case's gas reacting or inert: its model's twin of Mallard's listing (`_chemistry_twins`)."""
        current = (self.gas_models or {}).get("current") or ""
        kind, twin, _ = self._chemistry_twins().get(current, ("", "", ""))
        if not kind:
            raise ValueError("this gas model has no reacting and inert forms")
        if (kind == "reacting") != reacting:
            self.set_gas_model(twin)

    def _feature_switches(self, groups: list[Group]) -> None:
        """A switch on each optional feature's group, on only while the input has its table; the groups under
        one that is off are hidden, and its own `enabled` key is the switch's."""
        off: list[str] = []
        seen: set[str] = set()
        for g in groups:
            base = g.id.split("#")[0]
            if base in off or any(base.startswith((o + ".", o + "[")) for o in off):
                g.hidden = True
                continue
            f = FEATURES.get(self.catalog_key(base)) if base else None
            if f is None or base in seen:  # one switch per table, on its first group
                continue
            seen.add(base)
            value = self.doc.get(base)
            key = f"{base}.{f.enabled_key}" if f.enabled_key else ""
            twin = self._model_twin(key)
            on = self._feature_on(base)
            # Chemistry on a gas without it: which reacting model is the user's to choose, before any file is asked
            choose = (
                [o for o in self.gas_model_options() if o["chemistry"] == "reacting"]
                if f.needs_mechanism and not on and not twin
                else []
            )
            g.feature = {
                "path": base,
                "name": f.name,
                "blurb": twin[1] if twin else f.blurb,
                "twin": bool(twin),
                "on": on,
                "content": has_content(f, value),
                "key": key,
                "choose": choose,
                "mechanism": not on and not twin and not choose and missing_mechanism(f, self.doc.data),
                "unavailable": "" if on or twin else self.unread_reason(base),
                "table": self.table_info() if f.needs_mechanism and on else {},
            }
            if f.enabled_key:
                g.rows = [r for r in g.rows if r.path != g.feature["key"]]
            if not on:
                off.append(base)
                g.collapsed = False

    def set_feature(self, path: str, on: bool, mechanism: str = "") -> None:
        """Turn a table feature on (its table, empty, its required keys flagged where it is shown; or its `enabled`
        key back to the default) or off (its table and everything in it): one step to undo. Chemistry needs a mixture
        with a mechanism, given as `mechanism` when the physics has none."""
        f = FEATURES[self.catalog_key(path)]
        if f.enabled_key and self._model_twin(f"{path}.{f.enabled_key}"):
            self.set_reacting(on)
            return
        value = self.doc.get(path)
        if on == is_on(f, value):
            return
        if on and mechanism:
            self.doc.set("physics.gas", "mixture")
            self.doc.set("physics.mechanism", mechanism)
        elif on and missing_mechanism(f, self.doc.data):
            raise ValueError(f"{f.name} needs a reacting mixture: choose its mechanism")
        if on and isinstance(value, dict):
            try:
                self.doc.delete(f"{path}.{f.enabled_key}")
            except KeyError:  # an inline table
                self.doc.set(path, {k: v for k, v in value.items() if k != f.enabled_key})
        elif on:
            self.doc.add_table(path)
        else:
            self.doc.delete_table(path)
        self.doc.commit()

    def reset_key(self, path: str) -> None:
        """Back to the default (or the preset's value): the key leaves the input."""
        if self.doc.has(path):
            self.doc.delete(path)
            self.doc.commit()

    def _zone_groups(self, zone: str) -> tuple[list[Group], str | None]:
        groups: list[Group] = []
        z = next((z for z in self.zones() if z["zone"] == zone), None)
        path = f'boundaries[name = "{zone}"]' if z and "index" in z else None
        if path:
            groups += self._table_groups(path, "Boundary condition")
            el = self.doc.get(path) or {}
            coords = []
            for key in COORDINATE_KEYS:
                if row := self._key_row(f"{path}.{key}", el):
                    row.widget = "pick" if not (row.unread or row.readonly) else row.widget
                    coords.append(row)
            local = [
                r
                for g in groups
                for r in g.rows
                if r.path in {f"{path}.{k}" for k in LOCAL_COORDINATE_KEYS} and (r.set or self.applies(r.path))
            ]
            for g in groups:
                g.rows = [r for r in g.rows if r.label not in COORDINATE_KEYS and r not in local]
            tables = [
                g for g in groups if g.id == f"{path}.data" or g.id.startswith((f"{path}.data[", f"{path}.data."))
            ]
            groups = [g for g in groups if g not in tables] + tables
            # docs/input.md "Local coordinates": what an entry's expressions of u, v and n read
            groups.append(Group("Local coordinates", coords + local, note="pick on the view"))
        else:
            options = (self.catalog.get("boundaries.type") or KeyInfo("boundaries.type")).values
            groups.append(
                Group(
                    "Boundary condition",
                    [
                        Row(
                            path=f"zone:{zone}",
                            label="type",
                            value="",
                            set=False,
                            widget="assign",
                            options=options,
                            severity="error",
                            error="no condition: pick one to add its [[boundaries]] element",
                        )
                    ],
                )
            )
        info = [
            Row(
                path="",
                label="faces",
                value=grouped(z["faces"]) if z and z.get("faces") else "",
                set=True,
                readonly=True,
            )
        ]
        region = next((r for r in (self.structure.regions if self.structure else []) if r["name"] == zone), None)
        if region:
            info.append(
                Row(
                    path="",
                    label="area" if region.get("dimension") == 2 else "length",
                    value=f"{region['measure']:.6g}",
                    set=True,
                    readonly=True,
                )
            )
        details = next(
            (b.get("details") for b in (self.structure.boundaries if self.structure else []) if b["zone"] == zone), ""
        )
        if details:
            info.append(Row(path="", label="patch", value=str(details), set=True, readonly=True))
        groups.append(Group("Zone", info, note="from check"))
        return groups, path

    def _region_groups(self, ident: str) -> tuple[list[Group], str | None]:
        groups: list[Group] = []
        path: str | None = ident if self.doc.has(ident) else None
        if path:
            value = self.doc.get(path)
            if isinstance(value, dict):
                if len(parse_path(path)) == 2 and self.is_named(str(parse_path(path)[0])):
                    groups = self._table_groups(path, "Shape")
                    if not groups or groups[0].id != path:
                        groups.insert(0, Group("Shape", [], id=path))
                    groups[0].entry = path
                else:
                    groups.append(Group("Shape", [self._row(f"{path}.{k}", v, True) for k, v in value.items()]))
        name = ident.removeprefix("regions.")
        want = canonical(self.doc, ident) or ident
        region = next(
            (
                r
                for r in (self.structure.regions if self.structure else [])
                if r["name"] == name or canonical(self.doc, r["name"]) == want
            ),
            None,
        )
        if region:
            rows = [
                Row("", "dimension", str(region.get("dimension")), True, readonly=True),
                Row("", "cells", str(region.get("cells")), True, readonly=True),
                Row("", "measure", f"{region.get('measure', 0):.6g}", True, readonly=True),
            ]
            if region.get("surface") is not None:
                rows.append(Row("", "surface", f"{region['surface']:.6g}", True, readonly=True))
            groups.append(Group("On the mesh", rows, note="from check"))
        users = self.used_by(name)
        if users:
            groups.append(Group("Used by", [Row(u, "", u, True, readonly=True) for u in users]))
        return groups, path

    def used_by(self, region: str) -> list[str]:
        """Every element whose value names this region (by its name in [regions] or of the mesh)."""
        out: list[str] = []

        def walk(node: Any, prefix: list[str | int]) -> None:
            if isinstance(node, dict):
                for k, v in node.items():
                    if prefix == [] and k == "regions":
                        continue
                    walk(v, [*prefix, k])
            elif isinstance(node, list):
                for i, v in enumerate(node):
                    walk(v, [*prefix, i])
            elif node == region and prefix and prefix[-1] != "name" and prefix[0] != "boundaries":
                out.append(format_path(prefix))

        walk(self.doc.data, [])
        return out

    # Runs

    def launch_places(self) -> list[dict[str, str]]:
        """Where the Run dialog can start a new run: this machine, then each remote, with `why` it cannot (no run
        root, or no Mallard install on an SSH remote) where that is so."""
        out = [{"value": LOCAL, "label": "this machine (local)", "why": ""}]
        for name, remote in sorted(self.data.remotes.remotes.items()):
            why = ""
            if self.data.copy_root(RunRecord("run"), name) is None:
                why = "no run root: set one in Remotes"
            elif remote.backend != "k8s" and not remote.installs:
                why = "no Mallard install: add one in Remotes"
            kind = {"slurm": "Slurm", "k8s": "Kubernetes"}.get(remote.backend, remote.backend.upper())
            out.append({"value": name, "label": f"{name} ({kind})", "why": why})
        return out

    def start_run(
        self,
        restart_from: str = "",
        ranks: int = 1,
        restart_path: str = "",
        converted: str = "",
        where: str = LOCAL,
        progress: Callable[[int, int, str], None] | None = None,
    ) -> ActiveRun:
        """A new run of the case's input; `restart_from` names a run whose restart initializes it: `restart_path`,
        one of its `restarts`, else its last, or that restart `converted` to the case's gas (`convert_restart`). A
        build that polls control files gets them turned on, so the run can be changed from wherever its files
        are. `where` names a remote to start it on instead, with its input files staged there (`progress`)."""
        self.require_saved()
        if self.run_blocked:
            raise RuntimeError(f"cannot run: {self.run_blocked}")
        if where != LOCAL:
            return self._start_remote_run(where, ranks, restart_from, progress)
        restart = ""
        if restart_from:
            record = self.project.run(restart_from)
            restart = converted or self.verified_restart(record, self._restart_entry(record, restart_path))
        name = self.project.new_run_name(self.input_path.stem)
        run_dir = self.project.root / "runs" / name
        polls = self.backend.ctl is None and self.mallard.capabilities().set_file
        settings = [f"control_file_interval={CONTROL_FILE_INTERVAL}"] if polls else []
        spec = RunSpec(
            name=name,
            input_file=self.input_path,
            run_dir=str(run_dir),
            restart=restart,
            ranks=max(1, ranks),
            settings=settings,
        )
        job = self.backend.submit(spec)
        record = RunRecord(
            name=name,
            home={"remote": "local", "directory": f"runs/{name}"},
            input=self.input_path.name,
            input_sha256=sha256_file(self.input_path),
            mallard=self.mallard.version(),
            job=job.id,
        )
        self.project.save_run(record)
        follower = RunLogFollower(
            run_dir / "mallard.jsonl", read_file=lambda path, off: self.backend.read_file(job, path, off)
        )
        run = ActiveRun(record, job, follower)
        self.active[name] = run
        return run

    def _start_remote_run(
        self, where: str, ranks: int, restart_from: str, progress: Callable[[int, int, str], None] | None
    ) -> ActiveRun:
        if restart_from:
            raise RestartError(f"a restart on {where}: Data > Continue there checks it there first")
        name = self.project.new_run_name(self.input_path.stem)
        try:
            record, job, backend = self.relocator.start(where, self.input_path, name, ranks=ranks, progress=progress)
        except (RelocateError, RemoteError, TransferError, ValueError, KeyError, OSError) as e:
            raise RestartError(f"{where}: {e}") from e
        follower = RunLogFollower(
            Path(job.run_dir) / "mallard.jsonl", read_file=lambda path, off: backend.read_file(job, path, off)
        )
        run = ActiveRun(record, job, follower, backend=backend)
        self.active[name] = run
        return run

    def continue_run(self, name: str) -> ActiveRun:
        """Continue a stopped run in its own directory from its last restart, whose SHA-256 is checked first."""
        if name in self.active and self.active[name].state.active:
            raise RestartError(f"run {name} is running")
        record = self.project.run(name)
        if record.outcome not in RESUMABLE:
            raise RestartError(
                f"run {name}: {record.outcome or 'no outcome'}; continue needs one of {', '.join(RESUMABLE)}"
            )
        if record.home.get("remote", "local") != "local":
            raise RestartError(f"run {name}: on {record.home.get('remote')}; remote runs come with the remote launch")
        status = self.restart_status(record)
        if status.continuable is False:
            raise RestartError(f"run {name}: {'; '.join(status.reasons) or 'this Mallard does not continue from it'}")
        restart = self.verified_restart(record)
        run_dir = self.project.root / record.home.get("directory", f"runs/{name}")
        before = RunLogFollower(run_dir / "mallard.jsonl")
        before.poll()
        job = self.backend.submit(RunSpec(name, run_dir / "input.toml", str(run_dir), restart=restart, resume=True))
        record.job, record.outcome = job.id, ""
        self.project.save_run(record)
        follower = RunLogFollower(
            run_dir / "mallard.jsonl", read_file=lambda path, off: self.backend.read_file(job, path, off)
        )
        run = ActiveRun(record, job, follower, starts=before.state.starts + 1)
        self.active[name] = run
        return run

    @property
    def relocator(self) -> Relocator:
        return Relocator(self.data, self.mallard.executable, local_backend=self.backend)

    def continue_elsewhere(
        self, name: str, dst: str, progress: Callable[[int, int, str], None] | None = None
    ) -> tuple[ActiveRun, RestartCheck]:
        """A new run of the case at `dst` from run `name`'s newest restart, once `dst` has read that restart
        and found in it what the run's home finds."""
        if name in self.active and self.active[name].state.active:
            raise RestartError(f"run {name} is running")
        self.require_saved()
        record = self.project.run(name)
        new_name = self.project.new_run_name(self.input_path.stem)
        try:
            c = self.relocator.continue_elsewhere(record, dst, self.input_path, new_name, progress)
        except (RelocateError, RemoteError, TransferError, ValueError, KeyError, OSError) as e:
            raise RestartError(str(e)) from e
        backend = c.backend
        job = c.job
        follower = RunLogFollower(
            Path(job.run_dir) / "mallard.jsonl", read_file=lambda path, off: backend.read_file(job, path, off)
        )
        run = ActiveRun(c.record, job, follower, backend=None if dst == LOCAL else backend)
        self.active[new_name] = run
        return run, c.check

    def move_run(
        self, name: str, dst: str, progress: Callable[[int, int, str], None] | None = None
    ) -> tuple[RunRecord, RestartCheck | None, list[str]]:
        """Copy run `name` to `dst` and make it its home; the old home's files are returned, left in place."""
        if name in self.active and self.active[name].state.active:
            raise RestartError(f"run {name} is running")
        try:
            return self.relocator.move(self.project.run(name), dst, progress)
        except (RelocateError, RemoteError, TransferError, ValueError, KeyError, OSError) as e:
            raise RestartError(str(e)) from e

    def restarts(self, name: str) -> list[dict[str, Any]]:
        """Every restart file run `name`'s log recorded, newest first: path, step, t, bytes and its hash."""
        active = self.active.get(name)
        st = active.follower.state if active else self.open_run(self.project.run(name))
        out: list[dict[str, Any]] = []
        for o in st.outputs:
            if o.get("kind") != "restart" or not o.get("path"):
                continue
            path = str(o["path"])
            out.append({"path": path, "step": o.get("step"), "t": o.get("t"), "bytes": o.get("bytes")})
            out[-1] |= self._sha_of(st, path)
        return list(reversed(out))

    def _restart_entry(self, record: RunRecord, path: str) -> dict[str, Any]:
        if not path or path == record.last_restart.get("path"):
            return record.last_restart
        for entry in self.restarts(record.name):
            if entry["path"].removeprefix("./") == path.removeprefix("./"):
                return entry
        raise RestartError(f"run {record.name}: no restart {path} in its run log")

    def _staged_input(self) -> Path:
        """The input as the run directory gets it, so its file paths and settings are the run's."""
        staged = self.view_dir / "restart-check" / "input.toml"
        staged.parent.mkdir(exist_ok=True)
        staged.write_text(run_input(self.checked_path, absolute_paths=True), encoding="utf-8")
        return staged

    def restart_check(self, name: str, path: str = "", converted: str = "") -> dict[str, Any]:
        """What a new run of the case from run `name`'s restart `path` (else its last), or from its `converted`
        file, does with each key the case changes from the input the file was written with (`mallard check
        --restart`'s `restart`): `changes`, and `known` false from builds that do not classify them."""
        record = self.project.run(name)
        entry = self._restart_entry(record, path)
        try:
            file = converted or self.verified_restart(record, entry)
        except RestartError as e:
            return {"path": entry.get("path", path), "error": str(e), "known": False, "changes": []}
        report = self.mallard.check(self._staged_input(), None, [*self.launch.args(), "--restart", file])
        restart = report.data.get("restart")
        out: dict[str, Any] = {"path": entry.get("path", path), "error": "", "known": isinstance(restart, dict)}
        out["changes"] = list(restart.get("changes") or []) if isinstance(restart, dict) else []
        blocked = any(c.get("effect") == "incompatible" for c in out["changes"])
        if report.errors and not report.data.get("setup_done") and not blocked:
            out["error"] = "; ".join(d.message for d in report.diagnostics if d.severity == "error")
        return out

    def convert_preview(self, name: str, path: str = "") -> dict[str, Any] | None:
        """What converting run `name`'s restart `path` (else its last) to the case's gas would do, from Mallard's
        dry run (`mallard-restart-convert`): None when the file already holds the case's gas or the build cannot
        convert."""
        record = self.project.run(name)
        file = self.verified_restart(record, self._restart_entry(record, path))
        summary = self.mallard.restart_convert(Path(file), self._staged_input())
        return summary if summary and summary.get("rule") else None

    def convert_restart(self, name: str, path: str, accept: str) -> Path:
        """Run `name`'s restart `path` converted to the case's gas, written under `converted/` of the project;
        `accept` is the mapping rule the user accepted (Mallard refuses an inexact conversion without it)."""
        record = self.project.run(name)
        file = Path(self.verified_restart(record, self._restart_entry(record, path)))
        out = self.project.root / "converted" / f"{name}-{file.stem}.restart"
        out.parent.mkdir(exist_ok=True)
        summary = self.mallard.restart_convert(file, self._staged_input(), out, accept)
        if summary is None:
            raise RestartError("this Mallard cannot convert restart files")
        return Path(str(summary.get("written") or out))

    def lineage(self, name: str) -> list[dict[str, Any]]:
        """The restarts run `name` descends from, nearest first: each file, its step and the project's run that
        wrote it (empty where the project has none of that run_id)."""
        by_id = {r.run_id: r for r in self.project.runs() if r.run_id}
        out: list[dict[str, Any]] = []
        seen = {name}
        record: RunRecord | None = self.project.run(name)
        while record is not None:
            active = self.active.get(record.name)
            start = (active.follower.state if active else self.open_run(record)).start
            of = (start or {}).get("restart_of") or {}
            if not of.get("file"):
                break
            parent = by_id.get(str(of.get("run_id") or ""))
            out.append({"file": str(of["file"]), "step": of.get("step"), "run": parent.name if parent else ""})
            record = parent if parent and parent.name not in seen else None
            if record is not None:
                seen.add(record.name)
        return out

    def verified_restart(self, record: RunRecord, entry: dict[str, Any] | None = None) -> str:
        """The absolute path of one of the run's restarts (`entry`, else its last), once its SHA-256 matches the
        one its run log recorded."""
        entry = record.last_restart if entry is None else entry
        if not entry.get("path"):
            raise RestartError(f"run {record.name}: no restart recorded")
        home = self.data.home(record)
        path = home.path(str(entry["path"]).removeprefix("./"))
        expected = entry.get("sha256")
        if expected and entry.get("chunk_bytes"):
            found = tree_at(home.location, path, int(entry["chunk_bytes"]))
            if found is None:
                raise RestartError(f"{path}: missing")
            if f"tree:{found}" != expected:
                raise RestartError(f"{path}: chunk tree {found[:12]} is not the recorded {expected[5:17]}")
        elif expected:
            found = home.location.hash_files([(path, None)]).get(path)
            if found is None:
                raise RestartError(f"{path}: missing")
            if found != expected:
                raise RestartError(f"{path}: SHA-256 {found[:12]} is not the recorded {expected[:12]}")
        return path

    def poll_run(self, name: str) -> RunState:
        run = self.active[name]
        run.follower.poll()
        run.state = (run.backend or self.backend).state(run.job)
        st = run.follower.state
        changed = False
        if st.run_id and run.record.run_id != st.run_id:
            run.record.run_id, changed = st.run_id, True
        if st.end is not None and run.started and not run.record.outcome:
            run.record.outcome = str(st.end.get("outcome", ""))
            for key in ("last_snapshot", "last_restart"):
                if st.end.get(key):
                    entry = {"path": st.end[key].get("path", "")}
                    entry |= self._sha_of(st, entry["path"])
                    setattr(run.record, key, entry)
            changed = True
        if changed:
            self.project.save_run(run.record)
        return st

    @staticmethod
    def _sha_of(st: RunState, path: str) -> dict[str, Any]:
        """The recorded hash of a file: its SHA-256, or its chunk tree's root (#1329) and chunk size."""
        for out in reversed(st.outputs):
            for f in out.get("files", []):
                if f.get("path") != path:
                    continue
                if f.get("sha256"):
                    return {"sha256": str(f["sha256"])}
                if f.get("sha256_tree") and f.get("chunk_bytes"):
                    return {"sha256": f"tree:{f['sha256_tree']}", "chunk_bytes": int(f["chunk_bytes"])}
        return {}

    def open_run(self, record: RunRecord) -> RunState:
        """A finished or earlier run, read from its run log where the run is (a remote's run over its shell)."""
        if record.home.get("remote", LOCAL) == LOCAL:
            directory = self.project.root / record.home.get("directory", f"runs/{record.name}")
            follower = RunLogFollower(directory / "mallard.jsonl")
        else:
            home = self.data.home(record)
            follower = RunLogFollower(
                Path(home.path("mallard.jsonl")),
                read_file=lambda path, off: home.location.read_bytes(home.path(path), off),
            )
        follower.poll()
        return follower.state

    # The results viewer

    def viewer(
        self, record: RunRecord, on_wait: Callable[[float], None] | None = None, login: bool = False
    ) -> tuple[Viewer, str]:
        """The viewer for a run and its directory there: a viewer process here for a local run, reading it in
        place; for a remote run, one viewer job per remote. Each starts on first use and serves every run of
        its place."""
        home = self.data.home(record)
        name = home.location.name
        viewer = self.viewers.get(name)
        if login and isinstance(viewer, RemoteViewer) and viewer.launch != "login":
            viewer = None  # the user chose the login node over the job that failed
        if isinstance(viewer, (StdioViewer, SocketViewer)) and not viewer.alive:
            viewer = None  # it timed out idle or its job ended: start another
        if viewer is None:
            if name == LOCAL:
                viewer = LocalViewer(Path("/"))
            else:
                location = self.data.location(name)
                remote = self.data.remotes.remotes[name]
                if isinstance(location, SshLocation):
                    viewer = start_remote_viewer(location.conn, remote, "/", on_wait=on_wait, login=login)
                elif isinstance(location, ShellLocation) and isinstance(location.conn, HelperPod):
                    viewer = K8sViewer(remote, location.conn, root="/", on_wait=on_wait)
                else:
                    raise ValueError(f"remote {name}: no viewer for its backend")
            self.viewers[name] = viewer
        return viewer, home.root

    def parallel_plan(self, record: RunRecord, cells: int) -> ParallelPlan:
        """The parallel viewer job a snapshot of `cells` cells would take: its ranks and cost, shown first."""
        name = self.data.home(record).location.name
        return plan(None if name == LOCAL else self.data.remotes.remotes[name], cells)

    def parallel_viewer(
        self, record: RunRecord, ranks: int, on_wait: Callable[[float], None] | None = None
    ) -> tuple[Viewer, str]:
        """A parallel viewer job (pvserver of `ranks` ranks) for what must be rendered whole: through Slurm on
        an SSH remote, with ParaView's own MPI here. It replaces the place's previous one."""
        home = self.data.home(record)
        name = home.location.name
        key = f"{name} (parallel)"
        old = self.viewers.pop(key, None)
        if old is not None:
            old.close()
        if name == LOCAL:
            try:
                viewer: Viewer = LocalParallelViewer("/", ranks)
            except ViewerError as e:
                raise ValueError(str(e)) from e
        else:
            location = self.data.location(name)
            if not isinstance(location, SshLocation):
                raise ValueError(f"remote {name}: the parallel viewer needs Slurm over SSH")
            remote = self.data.remotes.remotes[name]
            viewer = start_parallel_viewer(location.conn, remote, "/", ranks, DRIVER_DIR, on_wait=on_wait)
        self.viewers[key] = viewer
        return viewer, home.root

    def post_launcher(self, record: RunRecord) -> tuple[Launcher, str]:
        """Where a post-processing job of a run runs, and its directory there."""
        home = self.data.home(record)
        name = home.location.name
        if name == LOCAL:
            return LocalLauncher(self.mallard.executable, self.mallard.threads), home.root
        location = self.data.location(name)
        if not isinstance(location, SshLocation):
            raise ValueError(f"remote {name}: no post-processing jobs for its backend yet")
        return SlurmLauncher(location.conn, self.data.remotes.remotes[name]), home.root

    def signal_analyzer(self, record: RunRecord | None = None) -> Analyzer:
        """`mallard post signal` where the run's files are (this machine's Mallard without a run), one per place:
        each asks its Mallard once whether it has the command."""
        name = self.data.home(record).location.name if record is not None else LOCAL
        remote = None if name == LOCAL else self.data.remotes.remotes[name]
        try:
            mallard = mallard_command(remote, self.mallard.executable)
        except RelocateError:
            mallard = ["mallard"]
        key = (name, *mallard)
        if key not in self._analyzers:
            self._analyzers[key] = Analyzer(location_exec(self.data.location(name)), mallard)
        return self._analyzers[key]

    def batch_images(self, record: RunRecord) -> tuple[BatchImages, str]:
        """Images of a remote run rendered by batch jobs: when no live viewer can be reached."""
        home = self.data.home(record)
        location = self.data.location(home.location.name)
        if not isinstance(location, SshLocation):
            raise ValueError(f"{home.location.name}: batch images are for SSH remotes")
        return BatchImages(location.conn, self.data.remotes.remotes[home.location.name]), home.root

    def close(self) -> None:
        """Viewer jobs and pods, and Kubernetes helper pods, end now rather than at their idle timeouts."""
        self.close_viewers()
        if self._data is not None:
            self._data.close()
        self.mallard.close()

    def close_viewers(self) -> None:
        for viewer in self.viewers.values():
            viewer.close()
        self.viewers.clear()

    def run_backend(self, name: str) -> Backend:
        run = self.active.get(name)
        return (run.backend if run else None) or self.backend

    def stop_run(self, name: str, wait: str = "done") -> ControlReply:
        """A restart and the final output, then the run ends: Mallard's answer once it has (`wait="done"`) or
        once it has the request (`"accepted"`)."""
        return self.run_backend(name).stop(self.active[name].job, wait)

    def checkpoint_run(self, name: str) -> ControlReply:
        return self.run_backend(name).checkpoint(self.active[name].job)


def expression_of(variables: list[str]) -> str:
    """What an expression key's badge says it takes: "an expression of x, y, z, t", "of t only"."""
    if not variables:
        return "an expression of constants only"
    return "an expression of " + ", ".join(variables) + (" only" if len(variables) == 1 else "")


def _summary(data: dict[str, Any], tables: tuple[str, ...], n_elements: int) -> str:
    """A section's value in the tree: its `type`, else its first set values."""
    if n_elements and len(tables) > 1:
        return f"{n_elements} item{'s' if n_elements != 1 else ''}"
    if n_elements:
        return str(n_elements)
    table = data.get(tables[0])
    if not isinstance(table, dict):
        return ""
    if isinstance(table.get("type"), str):
        return str(table["type"])
    strings = [v for v in table.values() if isinstance(v, str)]
    if strings:
        return " · ".join(strings[:2])
    numbers = [(k, v) for k, v in table.items() if isinstance(v, (int, float)) and not isinstance(v, bool)]
    return f"{numbers[0][0]} {display_value(numbers[0][1])}" if numbers else ""


def _in_unit(default: str, catalog_dimension: str, unit: str) -> str:
    """A catalog default (a number in SI) shown in the unit a field starts in."""
    found = dimension_of(catalog_dimension)
    if not default or not unit or found is None or unit == si_unit(found[1]):
        return default
    try:
        return convert(default, parse_unit(si_unit(found[1])), parse_unit(unit))[0]
    except (UnitError, ArithmeticError, ValueError):
        return default


def report_json(report: CheckReport | None) -> str:
    return json.dumps(report.data, indent=2) if report else ""

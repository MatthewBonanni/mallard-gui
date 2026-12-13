"""Signal analysis of a probe, force or integral column by `mallard post signal`, where the run's files are.

The GUI computes no spectrum or statistic itself: MSER-5's end of the transient, the batch-means intervals and
whether the mean has converged, Sokal's autocorrelation time and Welch's spectrum with its refined peak are
the solver's own (its probes' time spectra and `[statistics.convergence]`), read from `--format json`
(schema `mallard-signal`). Builds without the command (before 0.12.0, and any whose `mallard version --format
json` does not list the interface) get a note saying so, never other math.
"""

from __future__ import annotations

import json
import math
import re
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .mallard import Exec

SCHEMA = "mallard-signal"
VERSION = 1
MIN_MALLARD = "0.12.0"
NEEDS = f"Signal analysis needs Mallard ≥ {MIN_MALLARD} (mallard post signal)"
NEXT_MALLARD = "0.13.0"  # post signal's Hamming and Blackman windows, coefficient parts and running mean
WINDOWS = ("hann", "hamming", "blackman", "rectangular")
DETRENDS = ("constant", "linear", "none")
COEFFICIENTS = ("CD", "CL")
RUNNING = 120  # checkpoints of the running mean


def needs_next(what: str, plural: bool = False) -> str:
    return f"{what} need{'' if plural else 's'} Mallard ≥ {NEXT_MALLARD}"


@dataclass(frozen=True)
class Features:
    """What this Mallard's `post signal` takes, from its capabilities: the first release's set unless it lists
    more."""

    windows: tuple[str, ...] = ("hann", "rectangular")
    coefficients: tuple[str, ...] = COEFFICIENTS
    running: bool = False

    @classmethod
    def of(cls, capabilities: Mapping[str, Any] | None) -> Features:
        interfaces = (capabilities or {}).get("interfaces")
        signal = interfaces.get("signal") if isinstance(interfaces, Mapping) else None
        if not isinstance(signal, Mapping):
            return cls()
        windows = signal.get("windows")
        coefficients = signal.get("coefficients")
        return cls(
            windows=tuple(str(w) for w in windows) if isinstance(windows, list) else cls.windows,
            coefficients=tuple(str(c) for c in coefficients) if isinstance(coefficients, list) else COEFFICIENTS,
            running=signal.get("running") is True,
        )


DEFAULT_OVERLAP = 0.5


class SignalError(RuntimeError):
    """What `mallard post signal` refused, in its own words; or that this Mallard has no such command."""


def supports(capabilities: Mapping[str, Any] | None) -> bool:
    """Whether `mallard version --format json` lists the interface this module reads."""
    interfaces = (capabilities or {}).get("interfaces")
    signal = interfaces.get("signal") if isinstance(interfaces, Mapping) else None
    return isinstance(signal, Mapping) and signal.get("schema") == SCHEMA and signal.get("version") == VERSION


@dataclass(frozen=True)
class Request:
    """One `mallard post signal` command. Spectrum options at their defaults are left out, so a file whose
    samples are not equally spaced (forces written every N steps) still gets its statistics."""

    path: str
    column: str
    point: int | None = None
    t0: float | None = None
    t1: float | None = None
    tolerance: float | None = None
    window: str = "hann"
    segment: float | None = None
    overlap: float = DEFAULT_OVERLAP
    detrend: str = "constant"
    reference: str | None = None  # an inline TOML table, for CD and CL of a [[forces]] file
    running: int | None = None  # checkpoints of the running mean

    def args(self) -> list[str]:
        args = ["post", "signal", self.path, "--column", self.column]
        if self.point is not None:
            args += ["--point", str(self.point)]
        if self.t0 is not None or self.t1 is not None:
            lo = "" if self.t0 is None else repr(float(self.t0))
            hi = "" if self.t1 is None else repr(float(self.t1))
            args += ["--times", f"{lo}:{hi}"]
        if self.tolerance is not None:
            args += ["--tolerance", repr(float(self.tolerance))]
        if self.reference is not None:
            args += ["--reference", self.reference]
        if self.running is not None:
            args += ["--running", str(self.running)]
        if self.window != "hann":
            args += ["--window", self.window]
        if self.segment is not None:
            args += ["--segment", repr(float(self.segment))]
        if self.overlap != DEFAULT_OVERLAP:
            args += ["--overlap", repr(float(self.overlap))]
        if self.detrend != "constant":
            args += ["--detrend", self.detrend]
        return [*args, "--format", "json"]


def reference_table(rho: float, velocity: float, size: float, alpha: float, dim: int, lift: str = "") -> str:
    """`--reference` for a [[forces]] file: u at angle α (degrees) in the x-y plane, CL across it (in 3D along
    `lift`'s direction: "side" for z, else normal to u in the x-y plane)."""
    a = math.radians(alpha)

    def vector(v: Sequence[float]) -> str:
        return "[" + ", ".join(repr(c + 0.0) for c in v) + "]"  # + 0.0: no -0.0

    u = [velocity * math.cos(a), velocity * math.sin(a)] + ([0.0] if dim == 3 else [])
    parts = [f"rho = {rho!r}", f"u = {vector(u)}"]
    parts.append(f"area = {size!r}" if dim == 3 else f"length = {size!r}")
    if dim == 3:
        direction = [0.0, 0.0, 1.0] if lift == "side" else [-math.sin(a), math.cos(a), 0.0]
        parts.append(f"lift = {vector(direction)}")
    return "{" + ", ".join(parts) + "}"


@dataclass
class Statistics:
    samples: int
    stationary: bool
    t_stationary: float | None
    transient_samples: int
    mean: float
    mean_ci: float | None
    rms: float
    rms_ci: float | None
    variance: float
    variance_ci: float | None
    confidence: float
    batches: int
    batch_size: int
    tau: float  # samples
    tau_t: float | None
    n_eff: float
    tolerance: float | None
    converged: bool | None


@dataclass
class Spectrum:
    f: list[float]
    psd: list[float]
    df: float
    segments: int
    segment_samples: int
    segment: float
    window: str
    detrend: str
    overlap: float
    peak_f: float
    peak_psd: float
    amplitude: float
    f_units: str
    psd_units: str

    def positive(self) -> tuple[list[float], list[float]]:
        """The bins above zero frequency, for logarithmic axes."""
        pts = [(f, p) for f, p in zip(self.f, self.psd, strict=True) if f > 0]
        return [f for f, _ in pts], [p for _, p in pts]


@dataclass
class Autocorrelation:
    lag: list[float]  # samples
    t_lag: list[float] | None
    rho: list[float]
    tau: float
    window: int


@dataclass
class Running:
    """The mean of the analyzed samples up to each checkpoint, with its interval (None: too few batches)."""

    t: list[float]
    samples: list[int]
    mean: list[float]
    ci: list[float | None]


@dataclass
class Analysis:
    column: str
    units: str
    t_units: str
    samples: int
    t_first: float
    t_last: float
    uniform: bool
    dt: float | None
    statistics: Statistics
    autocorrelation: Autocorrelation
    spectrum: Spectrum | None
    notes: list[str] = field(default_factory=list)
    running: Running | None = None


def _opt(value: Any) -> float | None:
    return None if value is None else float(value)


def parse(data: Mapping[str, Any]) -> Analysis:
    """The analysis `--format json` printed; SignalError for another schema or version."""
    if data.get("schema") != SCHEMA or data.get("version") != VERSION:
        raise SignalError(f"mallard post signal: not {SCHEMA} version {VERSION}")
    s = data["statistics"]
    stats = Statistics(
        samples=int(s["samples"]),
        stationary=bool(s["stationary"]),
        t_stationary=_opt(s.get("t_stationary")),
        transient_samples=int(s["transient_samples"]),
        mean=float(s["mean"]),
        mean_ci=_opt(s.get("mean_ci")),
        rms=float(s["rms"]),
        rms_ci=_opt(s.get("rms_ci")),
        variance=float(s["variance"]),
        variance_ci=_opt(s.get("variance_ci")),
        confidence=float(s["confidence"]),
        batches=int(s["batches"]),
        batch_size=int(s["batch_size"]),
        tau=float(s["tau"]),
        tau_t=_opt(s.get("tau_t")),
        n_eff=float(s["n_eff"]),
        tolerance=_opt(s.get("tolerance")),
        converged=None if s.get("converged") is None else bool(s["converged"]),
    )
    a = data["autocorrelation"]
    acf = Autocorrelation(
        lag=[float(v) for v in a["lag"]],
        t_lag=[float(v) for v in a["t_lag"]] if a.get("t_lag") is not None else None,
        rho=[float(v) for v in a["rho"]],
        tau=float(a["tau"]),
        window=int(a["window"]),
    )
    sp = data.get("spectrum")
    spectrum = None
    if isinstance(sp, Mapping):
        units = sp.get("units") or {}
        spectrum = Spectrum(
            f=[float(v) for v in sp["f"]],
            psd=[float(v) for v in sp["psd"]],
            df=float(sp["df"]),
            segments=int(sp["segments"]),
            segment_samples=int(sp["segment_samples"]),
            segment=float(sp["segment"]),
            window=str(sp["window"]),
            detrend=str(sp["detrend"]),
            overlap=float(sp["overlap"]),
            peak_f=float(sp["peak"]["f"]),
            peak_psd=float(sp["peak"]["psd"]),
            amplitude=float(sp["peak"]["amplitude"]),
            f_units=str(units.get("f", "")),
            psd_units=str(units.get("psd", "")),
        )
    r = data.get("running")
    running = (
        Running(
            t=[float(v) for v in r["t"]],
            samples=[int(v) for v in r["samples"]],
            mean=[float(v) for v in r["mean"]],
            ci=[_opt(v) for v in r["ci"]],
        )
        if isinstance(r, Mapping)
        else None
    )
    return Analysis(
        running=running,
        column=str(data["column"]),
        units=str(data.get("units", "")),
        t_units=str(data.get("t_units", "")),
        samples=int(data["samples"]),
        t_first=float(data["t_first"]),
        t_last=float(data["t_last"]),
        uniform=bool(data["uniform"]),
        dt=_opt(data.get("dt")),
        statistics=stats,
        autocorrelation=acf,
        spectrum=spectrum,
        notes=[str(n) for n in data.get("notes") or []],
    )


def _message(stderr: bytes, code: int) -> str:
    """Mallard's error line without its prefixes: `E-SIGNAL: FILE: has no column ...`."""
    lines = [ln.strip() for ln in stderr.decode("utf-8", "replace").splitlines() if ln.strip()]
    if not lines:
        return f"mallard post signal: exit status {code}"
    text = re.sub(r"^error\s+", "", lines[0], flags=re.I)
    return text.replace("mallard post signal: ", "", 1)


class Analyzer:
    """`mallard post signal` through `run` (where the run's files are) with the `mallard` invoked as `mallard`.
    Whether that Mallard has the command is asked once, of its own capabilities."""

    def __init__(self, run: Exec, mallard: Sequence[str]) -> None:
        self.run = run
        self.mallard = list(mallard)
        self._caps: Mapping[str, Any] | None = None
        self._asked = False
        self._lock = threading.Lock()

    def _capabilities(self) -> Mapping[str, Any] | None:
        with self._lock:
            if not self._asked:
                try:
                    code, out, _ = self.run([*self.mallard, "version", "--format", "json"])
                    data = json.loads(out) if code == 0 else None
                except (OSError, ValueError):
                    data = None
                self._caps = data if isinstance(data, Mapping) else None
                self._asked = True
            return self._caps

    @property
    def supported(self) -> bool:
        return supports(self._capabilities())

    @property
    def features(self) -> Features:
        return Features.of(self._capabilities())

    def analyze(self, request: Request) -> Analysis:
        """The analysis, with what this Mallard lacks left out (the running mean) or refused in words."""
        if not self.supported:
            raise SignalError(NEEDS)
        features = self.features
        if request.window not in features.windows:
            raise SignalError(needs_next(f"The {request.window} window"))
        if request.reference is not None and request.column not in features.coefficients:
            raise SignalError(needs_next(f"{request.column}, a pressure or viscous part,"))
        if request.running is not None and not features.running:
            request = replace(request, running=None)
        try:
            code, out, err = self.run([*self.mallard, *request.args()])
        except OSError as e:
            raise SignalError(f"mallard post signal: {e}") from e
        if code != 0:
            raise SignalError(_message(err, code))
        try:
            data = json.loads(out)
        except ValueError as e:
            raise SignalError("mallard post signal: no JSON on standard output") from e
        return parse(data)


def table(t: Sequence[float], y: Sequence[float], column: str, unit: str, t_unit: str) -> str:
    """A series as the CSV table `post signal` reads: a step, t and the column, with a units line."""
    lines = [f"step,t,{column}", f"# units: 1,{t_unit or '1'},{unit or '1'}"]
    lines += [f"{i},{a!r},{b!r}" for i, (a, b) in enumerate(zip(t, y, strict=True))]
    return "\n".join(lines) + "\n"

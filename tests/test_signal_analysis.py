"""Signal analysis is `mallard post signal`'s: the GUI builds its command, reads its JSON and shows its numbers;
a Mallard without the command (by its capabilities) gets a note naming the version that has it."""

from __future__ import annotations

import json
import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest

from mallard_gui.mallard import Mallard, local_exec
from mallard_gui.signal_analysis import (
    MIN_MALLARD,
    NEXT_MALLARD,
    RUNNING,
    Analyzer,
    Features,
    Request,
    SignalError,
    parse,
    reference_table,
    supports,
    table,
)

from .conftest import FIXTURES

SIGNAL = FIXTURES / "signal"
CAPS = {
    "schema": "mallard-capabilities",
    "version": 1,
    "interfaces": {"signal": {"schema": "mallard-signal", "version": 1}},
}


def fixture(name: str) -> dict[str, Any]:
    data: dict[str, Any] = json.loads((SIGNAL / name).read_text(encoding="utf-8"))
    return data


class Recorder:
    """An `Exec` answering `version` with `caps` and `post signal` with `reply`, recording each command."""

    def __init__(self, caps: dict[str, Any] | None, reply: tuple[int, bytes, bytes] = (0, b"", b"")) -> None:
        self.caps = caps
        self.reply = reply
        self.calls: list[list[str]] = []

    def __call__(self, argv: Sequence[str]) -> tuple[int, bytes, bytes]:
        self.calls.append(list(argv))
        if list(argv[1:3]) == ["version", "--format"]:
            return (0, json.dumps(self.caps).encode(), b"") if self.caps is not None else (2, b"", b"unknown command")
        return self.reply


NEXT = {
    **CAPS,
    "interfaces": {
        "signal": {
            "schema": "mallard-signal",
            "version": 1,
            "windows": ["hann", "hamming", "blackman", "rectangular"],
            "coefficients": ["CD", "CL", "CD_PRESSURE", "CD_VISCOUS", "CL_PRESSURE", "CL_VISCOUS"],
            "running": True,
        }
    },
}


def test_features_are_the_first_releases_unless_the_capabilities_list_more() -> None:
    first = Features.of(CAPS)
    assert first.windows == ("hann", "rectangular") and first.coefficients == ("CD", "CL") and not first.running
    later = Features.of(NEXT)
    assert "blackman" in later.windows and "CD_VISCOUS" in later.coefficients and later.running


def test_a_first_release_mallard_is_asked_only_what_it_takes() -> None:
    """Its windows, coefficients and no running mean: the rest is refused in words naming the Mallard that has
    it, and never computed here."""
    run = Recorder(CAPS, (0, json.dumps(fixture("wake_point_U_Y.json")).encode(), b""))
    analyzer = Analyzer(run, ["mallard"])
    with pytest.raises(SignalError, match=f"hamming window needs Mallard ≥ {NEXT_MALLARD}"):
        analyzer.analyze(Request("p.csv", "U_Y", window="hamming"))
    with pytest.raises(SignalError, match=f"needs Mallard ≥ {NEXT_MALLARD}"):
        analyzer.analyze(Request("f.csv", "CD_PRESSURE", reference="{rho = 1.0, u = [1.0, 0.0], length = 1.0}"))
    assert analyzer.analyze(Request("p.csv", "U_Y", running=RUNNING)).running is None
    assert "--running" not in run.calls[-1]
    newer = Recorder(NEXT, (0, json.dumps(fixture("wake_point_U_Y.json")).encode(), b""))
    Analyzer(newer, ["mallard"]).analyze(Request("p.csv", "U_Y", window="blackman", running=RUNNING))
    assert newer.calls[-1][newer.calls[-1].index("--running") + 1] == str(RUNNING)
    assert newer.calls[-1][newer.calls[-1].index("--window") + 1] == "blackman"


def test_spectrum_options_at_their_defaults_are_left_out() -> None:
    """A forces file's samples are not equally spaced: any spectrum option makes Mallard refuse it."""
    assert Request("/r/f.csv", "CD").args() == ["post", "signal", "/r/f.csv", "--column", "CD", "--format", "json"]
    args = Request(
        "/r/p.csv",
        "U_Y",
        point=3,
        t0=60.0,
        tolerance=0.01,
        window="rectangular",
        segment=20.0,
        overlap=0.25,
        detrend="linear",
    ).args()
    assert args == [
        "post", "signal", "/r/p.csv", "--column", "U_Y", "--point", "3", "--times", "60.0:", "--tolerance", "0.01",
        "--window", "rectangular", "--segment", "20.0", "--overlap", "0.25", "--detrend", "linear", "--format", "json",
    ]  # fmt: skip
    assert "--times" in (a := Request("p", "P", t1=5.0).args()) and a[a.index("--times") + 1] == ":5.0"


def test_reference_turns_u_by_alpha_and_lift_in_3d() -> None:
    assert reference_table(1.2, 0.2, 1.0, 0.0, 2) == "{rho = 1.2, u = [0.2, 0.0], length = 1.0}"
    three = "{rho = 1.0, u = [2.0, 0.0, 0.0], area = 3.0, lift = [0.0, 1.0, 0.0]}"
    assert reference_table(1.0, 2.0, 3.0, 0.0, 3) == three
    assert reference_table(1.0, 2.0, 3.0, 0.0, 3, lift="side").endswith("lift = [0.0, 0.0, 1.0]}")


def test_support_is_read_from_the_capabilities_not_the_version() -> None:
    assert supports(CAPS)
    assert not supports({**CAPS, "interfaces": {"signal": {"schema": "mallard-signal", "version": 2}}})
    assert not supports({"schema": "mallard-capabilities", "interfaces": {}})
    assert not supports(None)


def test_a_mallard_without_post_signal_gets_a_note_and_no_analysis() -> None:
    for caps in (None, {"schema": "mallard-capabilities", "version": 1, "interfaces": {}}):
        run = Recorder(caps)
        analyzer = Analyzer(run, ["mallard"])
        with pytest.raises(SignalError, match=f"needs Mallard ≥ {MIN_MALLARD}"):
            analyzer.analyze(Request("p.csv", "P"))
        with pytest.raises(SignalError):
            analyzer.analyze(Request("p.csv", "U"))
        assert [c[1] for c in run.calls] == ["version"]  # asked once, and nothing else run


def test_mallards_refusal_is_shown_in_its_words() -> None:
    err = (
        b"Error E-SIGNAL: mallard post signal: f.csv: has samples not equally spaced in time, which a spectrum "
        b"needs. Give the probe a time_interval.\n  docs/guide/running.md#e-signal\n"
    )
    with pytest.raises(SignalError) as e:
        Analyzer(Recorder(CAPS, (1, b"", err)), ["mallard"]).analyze(Request("f.csv", "CD", window="rectangular"))
    assert str(e.value).startswith("E-SIGNAL: f.csv: has samples not equally spaced")


def test_the_analysis_is_read_as_mallard_wrote_it() -> None:
    raw = fixture("wake_point_U_Y.json")
    a = Analyzer(Recorder(CAPS, (0, json.dumps(raw).encode(), b"")), ["mallard"]).analyze(Request("p.csv", "U_Y"))
    s, sp = a.statistics, a.spectrum
    assert sp is not None and a.uniform and a.dt == raw["dt"]
    assert (s.mean, s.mean_ci, s.rms, s.variance_ci, s.tau, s.converged) == tuple(
        raw["statistics"][k] for k in ("mean", "mean_ci", "rms", "variance_ci", "tau", "converged")
    )
    assert (sp.f, sp.psd, sp.peak_f, sp.amplitude) == (
        raw["spectrum"]["f"], raw["spectrum"]["psd"], raw["spectrum"]["peak"]["f"], raw["spectrum"]["peak"]["amplitude"]
    )  # fmt: skip
    f, _ = sp.positive()
    assert f == raw["spectrum"]["f"][1:]  # the zero bin is left off logarithmic axes
    assert a.autocorrelation.t_lag == raw["autocorrelation"]["t_lag"]
    forces = parse(fixture("forces_CL.json"))
    assert not forces.uniform and forces.spectrum is None and forces.statistics.tau_t is None


def test_another_schema_is_not_read() -> None:
    with pytest.raises(SignalError, match="mallard-signal"):
        parse({**fixture("forces_CL.json"), "version": 2})


def test_a_series_in_memory_is_written_as_the_table_post_signal_reads() -> None:
    assert table([0.0, 0.5], [1.0, 2.0], "P", "Pa", "s") == "step,t,P\n# units: 1,s,Pa\n0,0.0,1.0\n1,0.5,2.0\n"


@pytest.mark.mallard
def test_the_guis_analysis_is_mallards_own(real_mallard: Mallard, tmp_path: Path) -> None:
    """On the probe and forces files of a short cylinder run: what the GUI reads equals what `mallard post signal`
    prints, number for number, for the options the Analysis page sets."""
    for name in ("probe_wake_point.csv", "forces_cylinder.csv"):
        shutil.copy(SIGNAL / name, tmp_path / name)
    analyzer = Analyzer(local_exec, [str(real_mallard.executable)])
    if not analyzer.supported:
        pytest.skip(f"this mallard predates post signal (needs {MIN_MALLARD})")
    probe, forces = str(tmp_path / "probe_wake_point.csv"), str(tmp_path / "forces_cylinder.csv")
    requests = [
        Request(probe, "U_Y", tolerance=0.01),
        Request(probe, "P", t0=20.0, t1=55.0, window="rectangular", segment=10.0, overlap=0.25, detrend="linear"),
        Request(forces, "CD", reference=reference_table(1.0, 0.2, 1.0, 0.0, 2)),
        Request(forces, "CL", t0=10.0, reference=reference_table(1.0, 0.2, 1.0, 0.0, 2)),
    ]
    features = analyzer.features
    if features.running:
        reference = reference_table(1.0, 0.2, 1.0, 0.0, 2)
        requests += [
            Request(probe, "U_Y", window="hamming", segment=20.0, running=RUNNING, tolerance=0.01),
            Request(probe, "U_Y", t0=5.0, window="blackman", running=7),
            Request(forces, "CD_PRESSURE", reference=reference, running=RUNNING),
            Request(forces, "CD_VISCOUS", t0=10.0, reference=reference),
        ]
    for request in requests:
        direct = subprocess.run(
            [str(real_mallard.executable), *request.args()], capture_output=True, check=True, text=True
        ).stdout
        raw = json.loads(direct)
        got = analyzer.analyze(request)
        s = raw["statistics"]
        assert (got.statistics.t_stationary, got.statistics.mean, got.statistics.mean_ci) == (
            s["t_stationary"], s["mean"], s["mean_ci"]
        )  # fmt: skip
        assert (got.statistics.rms, got.statistics.rms_ci, got.statistics.variance, got.statistics.n_eff) == (
            s["rms"], s["rms_ci"], s["variance"], s["n_eff"]
        )  # fmt: skip
        assert (got.statistics.tau, got.statistics.converged) == (s["tau"], s["converged"])
        assert got.autocorrelation.rho == raw["autocorrelation"]["rho"]
        if request.running is not None:
            assert got.running is not None
            assert (got.running.t, got.running.mean, got.running.ci) == (
                raw["running"]["t"], raw["running"]["mean"], raw["running"]["ci"]
            )  # fmt: skip
        if raw["spectrum"] is None:
            assert got.spectrum is None
        else:
            assert got.spectrum is not None
            assert (got.spectrum.f, got.spectrum.psd) == (raw["spectrum"]["f"], raw["spectrum"]["psd"])
            assert (got.spectrum.peak_f, got.spectrum.amplitude, got.spectrum.segments) == (
                raw["spectrum"]["peak"]["f"], raw["spectrum"]["peak"]["amplitude"], raw["spectrum"]["segments"]
            )  # fmt: skip

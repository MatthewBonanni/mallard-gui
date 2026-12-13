from __future__ import annotations

import json
import shlex
import time
import tomllib
from collections.abc import Callable, Sequence
from pathlib import Path

import pytest

from mallard_gui.backends import JobState, LocalBackend, RunSpec, SlurmBackend, SshConnection
from mallard_gui.backends.base import Job, check_request
from mallard_gui.backends.ssh import RemoteError, Result, slurm_script
from mallard_gui.backends.staging import run_input
from mallard_gui.config import Install, Remote
from mallard_gui.live import LiveControl
from mallard_gui.mallard import Capabilities, ctl_control, ctl_reply, local_exec
from mallard_gui.runlog import RunLogFollower

from .conftest import FIXTURES

FAKE_CTL = str(FIXTURES / "fake-mallard-ctl")
CAPS = {"schema": "mallard-capabilities", "control": {"version": 2, "settings": [], "routes": [{"kind": "socket"}]}}


def stop_done(route: str = "socket") -> dict[str, object]:
    """`mallard ctl DIR stop --format json` as a v2 Mallard answers once the run has stopped."""
    return {
        "schema": "mallard-run-control",
        "version": 2,
        "id": "a",
        "run_id": "r",
        "directory": "/scratch/x",
        "route": route,
        "status": "done",
        "replies": [
            {"id": "a", "status": "accepted", "action": "stop", "step": 6776, "t": 112.9},
            {
                "id": "a",
                "status": "done",
                "action": "stop",
                "step": 6780,
                "t": 113,
                "message": "stopped at step 6780, t = 113; restart: restart_006780.restart",
                "result": {"restart": {"path": "restart_006780.restart"}},
            },
        ],
    }


def test_run_input_turns_on_control_files_and_absolutizes_existing_paths(cylinder_project: Path) -> None:
    text = run_input(cylinder_project / "input.toml", absolute_paths=True, control_files=True)
    data = tomllib.loads(text)
    assert data["run"]["control_file_interval"] == 10
    assert "control_file_interval" not in tomllib.loads(run_input(cylinder_project / "input.toml", True))["run"]
    assert data["mesh"]["filename"] == str((cylinder_project / "cylinder.msh").resolve())
    assert data["write_data"][0]["prefix"] == "./solut/cylinder"  # does not exist yet: stays relative
    assert "# Flow past a circular cylinder" in text
    remote = tomllib.loads(run_input(cylinder_project / "input.toml", absolute_paths=False))
    assert remote["mesh"]["filename"] == "cylinder.msh"


def test_run_input_keeps_a_set_control_interval(cylinder_project: Path) -> None:
    path = cylinder_project / "input.toml"
    path.write_text(path.read_text().replace("cfl = 1.0", "cfl = 1.0\ncontrol_file_interval = 3"))
    assert tomllib.loads(run_input(path, False, control_files=True))["run"]["control_file_interval"] == 3


def test_check_request() -> None:
    assert check_request("STOP") == "STOP"
    with pytest.raises(ValueError):
        check_request("../STOP")


class FakeSsh:
    """Records ssh invocations and answers remote commands from a table."""

    def __init__(self, replies: dict[str, Result] | None = None) -> None:
        self.calls: list[tuple[list[str], bytes | None]] = []
        self.replies = replies or {}
        self.files: dict[str, bytes] = {}

    def __call__(self, argv: Sequence[str], stdin: bytes | None) -> Result:
        self.calls.append((list(argv), stdin))
        if "-O" in argv:
            return Result(0, b"", b"")
        remote = shlex.split(argv[-1])
        if remote[:2] == ["sh", "-c"] and "cat >" in remote[2]:
            self.files[remote[4]] = stdin or b""
            return Result(0, b"", b"")
        for prefix, reply in self.replies.items():
            if argv[-1].startswith(prefix):
                return reply
        return Result(0, b"", b"")

    def remote_commands(self) -> list[str]:
        return [argv[-1] for argv, _ in self.calls]


def ok(text: str) -> Result:
    return Result(0, text.encode(), b"")


@pytest.fixture
def remote() -> Remote:
    return Remote(
        "cluster",
        "hpc",
        installs=[Install("/opt/mallard/bin/mallard", module="module load mallard/0.10")],
        defaults={"partition": "cpu", "account": "proj"},
    )


def backend(fake: FakeSsh, remote: Remote, tmp_path: Path) -> SlurmBackend:
    return SlurmBackend(remote, SshConnection("hpc", runner=fake, control_dir=tmp_path / "ssh"))


def test_ssh_uses_control_master_and_batch_mode(tmp_path: Path) -> None:
    fake = FakeSsh()
    conn = SshConnection("hpc", runner=fake, control_dir=tmp_path / "ssh", persist="5m")
    conn.run(["echo", "a b; rm -rf /"])
    argv, _ = fake.calls[0]
    assert argv[:-2] == [
        "ssh",
        "-o",
        "ControlMaster=auto",
        "-o",
        f"ControlPath={tmp_path}/ssh/%C",
        "-o",
        "ControlPersist=5m",
        "-o",
        "BatchMode=yes",
    ]
    assert argv[-2] == "hpc"
    assert shlex.split(argv[-1]) == ["echo", "a b; rm -rf /"]
    conn.close()
    assert fake.calls[-1][0][-3:] == ["-O", "exit", "hpc"]
    with pytest.raises(ValueError):
        SshConnection("-oProxyCommand=x")


def test_ssh_error_raises(tmp_path: Path) -> None:
    fake = FakeSsh({"false": Result(1, b"", b"boom")})
    conn = SshConnection("hpc", runner=fake, control_dir=tmp_path)
    with pytest.raises(RemoteError, match="boom"):
        conn.run(["false"])
    assert conn.run(["false"], check=False).returncode == 1


def test_slurm_script(remote: Remote) -> None:
    spec = RunSpec(
        "cyl 1",
        Path("input.toml"),
        "/scratch/runs/cyl",
        ranks=4,
        threads=8,
        options={"partition": "gpu", "time": "01:00:00"},
    )
    script = slurm_script(spec, "/opt/mallard/bin/mallard", "module load mallard")
    lines = script.splitlines()
    assert lines[0] == "#!/bin/bash"
    assert "#SBATCH --job-name='cyl 1'" in lines
    assert "#SBATCH --ntasks=4" in lines and "#SBATCH --cpus-per-task=8" in lines
    assert "#SBATCH --partition=gpu" in lines and "#SBATCH --time=01:00:00" in lines
    assert lines.index("module load mallard") < next(i for i, x in enumerate(lines) if x.startswith("srun"))
    spec.settings = ["control_file_interval=10"]
    assert "--set control_file_interval=10" in slurm_script(spec, "mallard", "")
    assert "srun /opt/mallard/bin/mallard -i input.toml --kokkos-num-threads=8" in lines


def test_slurm_submit_writes_files_and_parses_job_id(remote: Remote, cylinder_project: Path, tmp_path: Path) -> None:
    fake = FakeSsh({"sbatch": ok("4242;cluster\n")})
    b = backend(fake, remote, tmp_path)
    job = b.submit(
        RunSpec("input-1", cylinder_project / "input.toml", "/scratch/input-1", options={"partition": "debug"})
    )
    assert job == Job("4242", "/scratch/input-1", "slurm")
    assert tomllib.loads(fake.files["/scratch/input-1/input.toml"].decode())["run"]["control_file_interval"] == 10
    script = fake.files["/scratch/input-1/run.sbatch"].decode()
    assert "#SBATCH --partition=debug" in script and "#SBATCH --account=proj" in script
    assert fake.remote_commands()[-1] == "sbatch --parsable /scratch/input-1/run.sbatch"


def test_slurm_submit_rejects_relative_dir_and_bad_reply(
    remote: Remote, cylinder_project: Path, tmp_path: Path
) -> None:
    b = backend(FakeSsh({"sbatch": ok("Submitted batch job 1")}), remote, tmp_path)
    with pytest.raises(ValueError):
        b.submit(RunSpec("x", cylinder_project / "input.toml", "runs/x"))
    with pytest.raises(RemoteError):
        b.submit(RunSpec("x", cylinder_project / "input.toml", "/scratch/x"))


@pytest.mark.parametrize(
    ("squeue", "sacct", "state"),
    [
        ("RUNNING\n", "", JobState.RUNNING),
        ("PENDING\n", "", JobState.PENDING),
        ("", "COMPLETED\n", JobState.COMPLETED),
        ("", "CANCELLED by 1234\n", JobState.CANCELLED),
        ("", "TIMEOUT\n", JobState.FAILED),
        ("", "", JobState.UNKNOWN),
    ],
)
def test_slurm_state(remote: Remote, tmp_path: Path, squeue: str, sacct: str, state: JobState) -> None:
    b = backend(FakeSsh({"squeue": ok(squeue), "sacct": ok(sacct)}), remote, tmp_path)
    assert b.state(Job("7", "/scratch/x", "slurm")) == state


def test_slurm_queue(remote: Remote, tmp_path: Path) -> None:
    fake = FakeSsh({"squeue": ok("7|cyl|RUNNING|1:02|node01\n8|sph|PENDING|0:00|(Priority)\nbad line\n")})
    rows = backend(fake, remote, tmp_path).queue()
    assert rows == [
        {"id": "7", "name": "cyl", "state": "RUNNING", "time": "1:02", "reason": "node01"},
        {"id": "8", "name": "sph", "state": "PENDING", "time": "0:00", "reason": "(Priority)"},
    ]
    assert fake.remote_commands()[-1].endswith("--me")


def test_slurm_read_log_offset_and_control(remote: Remote, tmp_path: Path) -> None:
    log = b'{"type":"start"}\n{"type":"progress","t":1.0,"dt":0.1}\n'

    fake = FakeSsh()
    b = backend(fake, remote, tmp_path)

    def reply(argv: Sequence[str], stdin: bytes | None) -> Result:
        remote_argv = shlex.split(argv[-1])
        if remote_argv[:2] == ["sh", "-c"] and "tail -c" in remote_argv[2]:
            assert remote_argv[4] == "/scratch/x/mallard.jsonl"
            return Result(0, log[int(remote_argv[5]) - 1 :], b"")
        return fake(argv, stdin)

    b.conn.runner = reply
    job = Job("7", "/scratch/x", "slurm")
    f = RunLogFollower(Path("unused"), read=lambda off: b.read_log(job, off))
    f.poll()
    assert f.offset == len(log)
    assert f.state.series["run/dt"].values == [0.1]
    assert b.read_log(job, len(log)) == b""
    b.conn.runner = fake
    stopped = b.stop(job)  # a Mallard without `ctl` routes: the control file
    assert stopped.ok and stopped.status == "written"
    b.cancel(job)
    assert fake.remote_commands()[-2:] == ["touch /scratch/x/STOP", "scancel 7"]


def test_slurm_backend_needs_install(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        SlurmBackend(Remote("c", "hpc"))


def _wait_for(predicate, timeout: float = 120.0) -> None:  # type: ignore[no-untyped-def]
    end = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() > end:
            raise TimeoutError
        time.sleep(0.2)


def test_ctl_replies_say_what_the_run_did_or_why_not() -> None:
    done = ctl_reply(0, json.dumps(stop_done("srun")).encode(), b"")
    assert done.ok and done.status == "done" and done.route == "srun"
    assert done.text == "stopped at step 6780, t = 113; restart: restart_006780.restart"
    assert done.restart == "restart_006780.restart"
    accepted = {**stop_done(), "status": "accepted", "replies": [{"status": "accepted", "action": "stop", "step": 9}]}
    assert ctl_reply(0, json.dumps(accepted).encode(), b"").text == "accepted at step 9"
    timeout = {"error": {"code": -32001, "message": "no done reply before the timeout", "data": {"phase": "done"}}}
    late = ctl_reply(1, json.dumps(timeout).encode(), b"")
    assert not late.ok and late.status == "error" and late.text == "no done reply before the timeout"
    hint = ["kubectl", "exec", "-n", "ns", "pod", "--", "mallard", "ctl", "--direct", "/d", "stop"]
    unreachable = {"error": {"code": -32004, "message": "no route", "data": {"route_hint": {"argv": hint}}}}
    assert ctl_reply(1, json.dumps(unreachable).encode(), b"").hint == hint
    refused = {**stop_done(), "status": "refused", "replies": [{"status": "refused", "message": "the run is ending"}]}
    assert not ctl_reply(1, json.dumps(refused).encode(), b"").ok
    sent = {**stop_done("signal"), "status": "sent", "replies": []}
    assert ctl_reply(0, json.dumps(sent).encode(), b"").text.startswith("sent by signal")
    settings = [
        {"key": "t_stop", "value": "200", "applied": True, "message": "t_stop = 200 (was 160)"},
        {"key": "n_steps", "value": "0", "applied": False, "message": "one limit must remain"},
    ]
    set_done = {**stop_done(), "replies": [{"status": "done", "action": "set", "result": {"settings": settings}}]}
    assert ctl_reply(0, json.dumps(set_done).encode(), b"").applied == {"t_stop": "200"}
    usage = ctl_reply(2, b"", b"error E-USAGE: mallard: unknown command ctl")
    assert not usage.ok and "unknown command" in usage.text


def test_ctl_is_known_from_the_capabilities_mallard_reports() -> None:
    assert ctl_control(local_exec, [FAKE_CTL]) is not None
    without_routes = {"control": {"version": 1, "commands": ["stop"]}}
    assert ctl_control(lambda argv: (0, json.dumps(without_routes).encode(), b""), ["mallard"]) is None
    assert ctl_control(lambda argv: (2, b"", b"unknown option --format"), ["mallard"]) is None
    assert ctl_control(local_exec, ["/nonexistent/mallard"]) is None


def ctl_ssh(fake: FakeSsh, reply: dict[str, object]) -> Callable[[Sequence[str], bytes | None], Result]:
    """The login node of a Mallard with `mallard ctl`: its capabilities, and `reply` to every ctl request."""

    def run(argv: Sequence[str], stdin: bytes | None) -> Result:
        words = shlex.split(argv[-1])
        if "version" in words and "cat >" not in words[2]:
            fake.calls.append((list(argv), stdin))
            return ok(json.dumps(CAPS))
        if "ctl" in words:
            fake.calls.append((list(argv), stdin))
            return ok(json.dumps(reply))
        return fake(argv, stdin)

    return run


def test_slurm_runs_are_controlled_by_mallard_ctl_on_the_login_node(
    remote: Remote, cylinder_project: Path, tmp_path: Path
) -> None:
    fake = FakeSsh({"sbatch": ok("7\n")})
    b = backend(fake, remote, tmp_path)
    b.conn.runner = ctl_ssh(fake, stop_done("srun"))
    job = b.submit(RunSpec("input-1", cylinder_project / "input.toml", "/scratch/input-1"))
    assert "control_file_interval" not in tomllib.loads(fake.files["/scratch/input-1/input.toml"].decode())["run"]
    reply = b.stop(job)
    assert reply.ok and reply.route == "srun" and reply.restart == "restart_006780.restart"
    load = 'module load mallard/0.10 >/dev/null 2>&1; exec "$0" "$@"'
    assert shlex.split(fake.remote_commands()[-1]) == [
        *["sh", "-c", load, "/opt/mallard/bin/mallard", "ctl", "/scratch/input-1", "stop"],
        *["--wait", "done", "--timeout", "60", "--format", "json"],
    ]
    b.checkpoint(job)
    assert shlex.split(fake.remote_commands()[-1])[6:8] == ["checkpoint", "--wait"]
    assert not any("touch" in c for c in fake.remote_commands())
    assert sum("version" in c for c in fake.remote_commands()) == 1  # asked once


def test_remote_runs_take_live_settings_through_mallard_ctl(remote: Remote, tmp_path: Path) -> None:
    fake = FakeSsh()
    b = backend(fake, remote, tmp_path)
    set_done = {
        **stop_done(),
        "replies": [{"status": "done", "action": "set", "message": "t_stop = 200 (was 160)\n"}],
    }
    b.conn.runner = ctl_ssh(fake, set_done)
    live = LiveControl(None, Capabilities())  # type: ignore[arg-type]
    reply = live.apply(b, Job("7", "/scratch/x", "slurm"), None, {"t_stop": "200"}, ["t_stop"])
    assert reply.ok and reply.channel == "mallard ctl" and reply.text == "t_stop = 200 (was 160)"
    assert reply.applied == {}  # a reply without the result's settings confirms none
    assert shlex.split(fake.remote_commands()[-1])[4:8] == ["ctl", "/scratch/x", "set", "t_stop=200"]


def test_remote_runs_of_a_mallard_without_ctl_routes_get_no_live_settings(remote: Remote, tmp_path: Path) -> None:
    b = backend(FakeSsh(), remote, tmp_path)
    live = LiveControl(None, Capabilities(set_file=True))  # type: ignore[arg-type]
    assert live.channel(b, None) == ""
    assert not live.apply(b, Job("7", "/scratch/x", "slurm"), None, {"t_stop": "200"}, ["t_stop"]).ok


def test_local_runs_are_controlled_by_mallard_ctl(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    b = LocalBackend(Path(FAKE_CTL))
    run_dir = tmp_path / "r"
    run_dir.mkdir()
    job = Job("1", str(run_dir), "local")
    log = tmp_path / "ctl.log"
    monkeypatch.setenv("FAKE_CTL_LOG", str(log))
    reply = b.checkpoint(job)
    assert reply.ok and reply.status == "done" and reply.restart == "restart_000012.restart"
    assert log.read_text().split()[:3] == ["ctl", str(run_dir), "checkpoint"] and not (run_dir / "CHECKPOINT").exists()
    timeout = {"error": {"code": -32001, "message": "no done reply before the timeout", "data": {"phase": "done"}}}
    (run_dir / "ctl-reply.json").write_text(json.dumps(timeout))
    late = b.stop(job)
    assert not late.ok and late.text == "no done reply before the timeout"


@pytest.mark.mallard
def test_local_run_stops_on_stop_file(real_mallard, cylinder_project: Path) -> None:  # type: ignore[no-untyped-def]
    path = cylinder_project / "input.toml"
    path.write_text(
        path.read_text()
        .replace("t_stop = 160.0", "t_stop = 100000.0")
        .replace("check_interval = 2000", "check_interval = 5")
    )
    b = LocalBackend(real_mallard.executable, threads=2)
    job = b.submit(RunSpec("input-1", path, str(cylinder_project / "runs" / "input-1")))
    try:
        f = RunLogFollower(Path(job.run_dir) / "mallard.jsonl", read=lambda off: b.read_log(job, off))

        def progressed() -> bool:
            f.poll()
            return bool(f.state.last)

        _wait_for(progressed)
        assert b.state(job) == JobState.RUNNING
        b.stop(job)
        assert b.wait(job, timeout=120) in (0, 3)
        f.poll()
        assert f.state.status == "stopped"
        assert b.state(job) == JobState.COMPLETED
        assert LocalBackend(real_mallard.executable).state(job) == JobState.COMPLETED
    finally:
        b.cancel(job)


@pytest.mark.mallard
def test_a_local_run_is_set_checkpointed_and_stopped_through_mallard_ctl(  # type: ignore[no-untyped-def]
    real_mallard, cylinder_project: Path
) -> None:
    b = LocalBackend(real_mallard.executable, threads=2)
    if b.ctl is None:
        pytest.skip("this Mallard's ctl does not reach its runs (no control.routes)")
    path = cylinder_project / "input.toml"
    path.write_text(path.read_text().replace("t_stop = 160.0", "t_stop = 100000.0"))
    job = b.submit(RunSpec("input-1", path, str(cylinder_project / "runs" / "input-1")))
    run_dir = Path(job.run_dir)
    try:
        assert "control_file_interval" not in tomllib.loads((run_dir / "input.toml").read_text())["run"]
        f = RunLogFollower(run_dir / "mallard.jsonl", read=lambda off: b.read_log(job, off))

        def progressed() -> bool:
            f.poll()
            return bool(f.state.last)

        _wait_for(progressed)
        live = LiveControl(real_mallard, real_mallard.capabilities())
        reply = live.apply(b, job, run_dir, {"t_stop": "200000"}, ["t_stop"])
        assert reply.ok and reply.channel == "mallard ctl" and "t_stop = 200000 (was 100000)" in reply.text
        assert reply.applied == {"t_stop": "200000"}
        checkpoint = b.checkpoint(job)
        assert checkpoint.ok and checkpoint.status == "done" and (run_dir / checkpoint.restart).is_file()
        stop = b.stop(job)
        assert stop.ok and stop.text.startswith("stopped at step") and (run_dir / stop.restart).is_file()
        assert b.wait(job, timeout=120) == 3
        again = b.stop(job)
        assert not again.ok and "ended" in again.text
    finally:
        b.cancel(job)


def test_local_runs_take_settings_before_the_first_step(cylinder_project: Path, tmp_path: Path) -> None:
    fake = tmp_path / "mallard"
    fake.write_text('#!/bin/sh\n[ "$1" = version ] && exit 2\necho "$@" > args.txt\n')
    fake.chmod(0o755)
    b = LocalBackend(fake)
    spec = RunSpec("r", cylinder_project / "input.toml", str(tmp_path / "r"), settings=["control_file_interval=10"])
    job = b.submit(spec)
    b.wait(job, timeout=30)
    assert "--set control_file_interval=10" in (tmp_path / "r" / "args.txt").read_text()

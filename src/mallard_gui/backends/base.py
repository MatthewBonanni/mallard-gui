"""One interface for every place a case runs: local, SSH with Slurm (PBS and LSF later), Kubernetes later."""

from __future__ import annotations

import enum
import functools
from abc import ABC, abstractmethod
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from ..mallard import CTL_TIMEOUT, ControlReply, ctl_args, ctl_control, ctl_reply

CONTROL_FILES = ("STOP", "CHECKPOINT")
RUN_LOG = "mallard.jsonl"


class JobState(enum.Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"

    @property
    def active(self) -> bool:
        return self in (JobState.PENDING, JobState.RUNNING)


@dataclass
class RunSpec:
    """What to run: the case's input on the user's machine and where the run directory goes."""

    name: str
    input_file: Path
    run_dir: str
    ranks: int = 1
    threads: int = 2
    options: dict[str, str] = field(default_factory=dict)  # partition, account, time, ...
    # `--restart FILE`. With `resume`, the run continues in its own directory with its own input:
    # the run log, the CSV files and the snapshot series are appended to.
    restart: str = ""
    resume: bool = False
    settings: list[str] = field(default_factory=list)  # `--set KEY=VALUE`, before the first step


@dataclass
class Job:
    id: str
    run_dir: str
    backend: str


class Backend(ABC):
    kind: str

    @abstractmethod
    def submit(self, spec: RunSpec) -> Job:
        """Stage the input, write the job's files into the run directory and start it."""

    @abstractmethod
    def state(self, job: Job) -> JobState: ...

    @abstractmethod
    def read_file(self, job: Job, path: str, offset: int) -> bytes:
        """The bytes of a file in the run directory from `offset` on; empty if it does not exist yet."""

    def read_log(self, job: Job, offset: int) -> bytes:
        return self.read_file(job, RUN_LOG, offset)

    @abstractmethod
    def control(self, job: Job, request: str) -> None:
        """Write a control file (`STOP`, `CHECKPOINT`) into the run directory."""

    @abstractmethod
    def cancel(self, job: Job) -> None:
        """End the job at once, without the run's own stop (a restart is not written)."""

    @abstractmethod
    def exec(self, argv: Sequence[str]) -> tuple[int, bytes, bytes]:
        """Run a command where the run directory is: this machine, the remote's login node, a helper pod."""

    @abstractmethod
    def mallard_command(self) -> list[str]:
        """How `exec` runs this backend's `mallard`."""

    def run_hint(self, argv: Sequence[str]) -> tuple[int, bytes, bytes] | None:
        """Run the command `mallard ctl` names when its route's program is not where it ran; None: not here either."""
        return None

    @functools.cached_property
    def ctl(self) -> dict[str, Any] | None:
        """The `control` capabilities of this backend's Mallard when its `ctl` reaches runs and answers as JSON;
        None for older builds, whose runs are controlled by control files."""
        return ctl_control(self.exec, self.mallard_command())

    def request(
        self, job: Job, action: str, settings: Mapping[str, str] | None = None, wait: str = "done"
    ) -> ControlReply:
        """`mallard ctl RUN_DIR ACTION` where the run directory is, waiting for the run's answer."""
        timeout = CTL_TIMEOUT if wait == "done" else 30.0
        argv = [*self.mallard_command(), *ctl_args(job.run_dir, action, settings, timeout, wait)]
        reply = ctl_reply(*self.exec(argv))
        if reply.hint:
            hinted = self.run_hint(reply.hint)
            if hinted is not None:
                return ctl_reply(*hinted)
        return reply

    def stop(self, job: Job, wait: str = "done") -> ControlReply:
        """A restart and the final output, then the run ends."""
        return self._request(job, "STOP", wait)

    def checkpoint(self, job: Job, wait: str = "done") -> ControlReply:
        return self._request(job, "CHECKPOINT", wait)

    def _request(self, job: Job, request: str, wait: str) -> ControlReply:
        if self.ctl is not None:
            return self.request(job, request.lower(), wait=wait)
        self.control(job, request)
        return ControlReply(
            True, "written", f"{request} file written: the run acts on it within control_file_interval steps"
        )


def check_request(request: str) -> str:
    if request not in CONTROL_FILES:
        raise ValueError(f"control request {request!r}: one of {', '.join(CONTROL_FILES)}")
    return request

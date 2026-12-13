"""Campaigns: a campaign file of the case edited as a tree of sections (axes, design, run, quantities of
interest, continuation) checked by Mallard as it is typed, its points planned, run, resumed and followed, and its
results and refinement studies shown, all through `mallard campaign`."""

from __future__ import annotations

import asyncio
import contextlib
import itertools
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trame.widgets import html

from .. import switch
from ..campaign import (
    DOCS,
    CampaignDoc,
    CampaignFileError,
    Catalog,
    Driver,
    convergence_rows,
    convergence_series,
    counts,
    find_campaigns,
    log_spaced,
    new_campaign_text,
    point_rows,
    problems,
    results_series,
    results_table,
    run_args,
)
from ..export import PlotSpec
from ..mallard import Mallard, MallardError, Superseded, site_url
from ..plots import axis_label, line_plot
from .empty import empty_state
from .menu import context_menu
from .panes import list_splitter, list_style, splitter

if TYPE_CHECKING:
    from .app import App

POLL_SECONDS = 2.0
CHECK_GROUP = "campaign-check"
TABS = (("points", "Points"), ("results", "Results"), ("convergence", "Convergence"), ("toml", "{{ cp_file }}"))
SECTION_ICONS = {
    "general": "case",
    "group": "folder",
    "axis": "sliders",
    "design": "regions",
    "run": "run",
    "qoi": "analysis",
    "continuation": "restart",
}
POINT_MENU = (
    "[{id: 'run', label: 'Run this point', icon: icons.play, disabled: cp_driver || !cp_saved_ok, "
    "reason: cp_driver ? 'The campaign is running' : 'Save a valid campaign first'}, "
    "{id: 'retry', label: 'Retry this point', icon: icons.restart, disabled: cp_driver || p.status !== 'failed', "
    "reason: 'Only a failed point'}, "
    "{id: 'reveal', label: 'Show in file manager', icon: icons.folder}, "
    "{separator: true}, "
    "{id: 'stop', label: 'Stop this point', icon: icons.stop, danger: true, disabled: p.status !== 'running', "
    "reason: 'The point is not running'}]"
)


class CampaignPage:
    def __init__(self, app: App) -> None:
        self.app = app
        self.state = app.state
        self.doc: CampaignDoc | None = None
        self.catalog: Catalog | None = None
        self.driver: Driver | None = None
        self._status: dict[str, Any] | None = None
        self._plan: dict[str, Any] | None = None
        self._results: dict[str, Any] | None = None
        self._convergence: dict[str, Any] | None = None
        self._checks = itertools.count()
        self._check_task: asyncio.Task[None] | None = None
        self._poll_task: asyncio.Task[None] | None = None
        self._driver_seen = False
        s = self.state
        s.cp_files = []
        s.cp_unsupported = ""
        s.cp_file = ""
        s.cp_new = False
        s.cp_new_name = "campaign.toml"
        s.cp_tree = []
        s.cp_sel = "general"
        s.cp_title = ""
        s.cp_rows = []
        s.cp_mode = "values"
        s.cp_continuation = False
        s.cp_edited = False
        s.cp_can_undo = s.cp_can_redo = False
        s.cp_problem = {}
        s.cp_error = ""
        s.cp_force = False
        s.cp_checking = False
        s.cp_saved_ok = False
        s.cp_valid = False
        s.cp_axes = []
        s.cp_points = []
        s.cp_counts = {}
        s.cp_total = 0
        s.cp_done_pct = 0
        s.cp_point = ""
        s.cp_point_info = {}
        s.cp_point_log = ""
        s.cp_side = "props"
        s.cp_tab = "points"
        s.cp_busy = ""
        s.cp_driver = False
        s.cp_driver_log = ""
        s.cp_driver_cmd = ""
        s.cp_only = ""
        s.cp_concurrency = ""
        s.cp_text = ""
        s.cp_text_error = ""
        s.cp_help = {}
        s.cp_keys = []
        s.cp_res = {}
        s.cp_res_axes = []
        s.cp_res_qois = []
        s.cp_res_x = s.cp_res_y = s.cp_res_group = ""
        s.cp_res_plot = ""
        s.cp_res_error = ""
        s.cp_conv = []
        s.cp_conv_axes = []
        s.cp_conv_axis = ""
        s.cp_conv_order = ""
        s.cp_conv_error = ""
        s.cp_conv_pick = {}
        s.cp_conv_plot = ""
        s.cp_docs = ""
        app.server.enable_module({"styles": ["mallard_gui/campaign.css"]})
        trigger = app.server.trigger
        trigger("cp_select")(self.select)
        trigger("cp_set")(self.set_key)
        trigger("cp_pairs")(self.set_pairs)
        trigger("cp_point")(self.pick_point)
        trigger("cp_point_action")(self.point_action)
        trigger("cp_conv_pick")(self.pick_convergence)
        trigger("cp_open")(self.open_file)

    @property
    def mallard(self) -> Mallard:
        return self.app.session.mallard

    @property
    def root(self) -> Path:
        return self.app.session.project.root

    # Files

    def open(self) -> None:
        if self.catalog is None:
            keys = self.mallard.campaign_keys()
            if keys is None:
                self.state.cp_unsupported = (
                    "This Mallard has no campaign key catalog (mallard campaign keys), and with it none of the "
                    "campaign JSON this page reads: update Mallard to use campaigns here."
                )
                return
            self.catalog = Catalog.from_json(keys)
            self.state.cp_unsupported = ""
        files = find_campaigns(self.root)
        self.state.cp_files = [{"name": p.name} for p in files]
        self.state.cp_keys = sorted(set(self.app.session.catalog) | set(self.app.session.general))
        if self.doc is None and files:
            self.open_file(files[0].name)
        elif self.doc is not None:
            self._refresh_status()
        self._start_polling()

    def open_file(self, name: str) -> None:
        if self.doc is not None and self.doc.path.name == name:
            return
        if self.driver is not None and self.driver.running:
            self.state.cp_error = "the campaign running now keeps the page: stop it first"
            return
        if self.catalog is None:
            return
        try:
            self.doc = CampaignDoc(self.root / name, self.catalog)
        except CampaignFileError as e:
            self.state.cp_error = f"{name}: {e}"
            return
        s = self.state
        s.cp_file, s.cp_error, s.cp_force = name, "", False
        s.cp_point, s.cp_point_info, s.cp_side = "", {}, "props"
        self._status = self._plan = self._results = self._convergence = None
        s.cp_res, s.cp_res_plot, s.cp_conv, s.cp_conv_plot = {}, "", [], ""
        s.cp_driver_log, s.cp_driver_cmd = "", ""
        self._sync()
        self.select("general")
        self._check()

    def new_file(self, name: str) -> None:
        name = name.strip() or "campaign.toml"
        if not name.endswith(".toml"):
            name += ".toml"
        path = self.root / name
        if path.exists():
            self.state.cp_error = f"{name} exists: choose another name"
            return
        base = self.app.session.input_path.relative_to(self.root).as_posix()
        path.write_text(new_campaign_text(base, self.app.session.mallard.threads), encoding="utf-8")
        self.state.cp_new = False
        self.state.cp_files = [{"name": p.name} for p in find_campaigns(self.root)]
        self.open_file(name)
        self.select("axis:0")

    # Editing

    def _sync(self) -> None:
        """The tree, the form and the text from the document."""
        doc = self.doc
        s = self.state
        if doc is None:
            return
        problem = s.cp_problem or {}
        s.cp_tree = [
            {
                "id": x.id,
                "label": x.label,
                "note": x.note,
                "kind": x.kind,
                "child": x.index is not None,
                "bad": problem.get("section") == x.id,
            }
            for x in doc.sections()
        ]
        if not any(t["id"] == s.cp_sel for t in s.cp_tree):
            s.cp_sel = "general"
        self._form()
        s.cp_text, s.cp_text_error = doc.text, ""
        s.cp_edited, s.cp_can_undo, s.cp_can_redo = doc.edited, doc.can_undo, doc.can_redo
        s.cp_continuation = "continuation" in doc.data
        s.cp_axes = [str(a.get("name", "")) for a in doc.axes()]

    def _form(self) -> None:
        doc, s = self.doc, self.state
        if doc is None:
            return
        node = next((t for t in s.cp_tree if t["id"] == s.cp_sel), {"label": "", "kind": ""})
        s.cp_title = node["label"]
        s.cp_mode = doc.mode(s.cp_sel) if s.cp_sel.startswith("axis:") else ""
        rows = doc.rows(s.cp_sel)
        problem = s.cp_problem or {}
        for r in rows:
            r["error"] = (
                problem.get("field", "")
                if problem.get("section") == s.cp_sel and problem.get("key") == r["key"]
                else ""
            )
        s.cp_rows = rows
        anchor = doc.catalog.anchors.get(s.cp_sel.split(":")[0], "")
        s.cp_docs = site_url(f"{DOCS}#{anchor}") if anchor else ""

    def select(self, section: str) -> None:
        self.state.cp_sel = section
        self.state.cp_side = "props"
        self._form()

    def _edited(self, change: Callable[[], Any]) -> Any:
        if self.doc is None:
            return None
        try:
            out = change()
        except (CampaignFileError, ValueError) as e:
            self.state.cp_error = str(e)
            return None
        self.state.cp_error = ""
        self._sync()
        self._check()
        return out

    def set_key(self, key: str, text: str) -> None:
        assert self.doc is not None
        self._edited(lambda: self.doc.set(self.state.cp_sel, key, str(text)))  # type: ignore[union-attr]

    def set_pairs(self, key: str, pairs: list[dict[str, str]]) -> None:
        doc = self.doc
        if doc is None:
            return
        self._edited(lambda: doc.set_pairs(self.state.cp_sel, key, [(p["k"], p["v"]) for p in pairs]))

    def add_pair(self, key: str) -> None:
        doc = self.doc
        if doc is None:
            return
        row: dict[str, Any] = next((r for r in self.state.cp_rows if r["key"] == key), {})
        pairs: list[tuple[str, str]] = [(p["k"], p["v"]) for p in row.get("pairs", [])]
        name = "physics.mu" if key == "set" else next(iter(self.state.cp_axes), "x")
        pairs.append((name if name not in dict(pairs) else f"{name}_2", "1"))
        self._edited(lambda: doc.set_pairs(self.state.cp_sel, key, pairs))

    def set_mode(self, mode: str) -> None:
        doc = self.doc
        if doc is not None:
            self._edited(lambda: doc.set_mode(self.state.cp_sel, mode))

    def add(self, kind: str) -> None:
        doc = self.doc
        if doc is None:
            return
        section = self._edited(lambda: doc.add(kind))
        if section:
            self.select(section)

    def remove(self) -> None:
        doc, sel = self.doc, self.state.cp_sel
        if doc is None or ":" not in sel:
            return
        self._edited(lambda: doc.remove(sel))
        self.select("axes" if sel.startswith("axis") else "qois")

    def duplicate(self) -> None:
        doc, sel = self.doc, self.state.cp_sel
        if doc is None or ":" not in sel:
            return
        section = self._edited(lambda: doc.duplicate(sel))
        if section:
            self.select(section)

    def set_continuation(self, on: bool) -> None:
        doc = self.doc
        if doc is not None:
            self._edited(lambda: doc.set_continuation(bool(on)))

    def apply_text(self, text: str) -> None:
        doc = self.doc
        if doc is None:
            return
        try:
            doc.set_text(text)
        except CampaignFileError as e:
            self.state.cp_text_error = str(e)
            return
        self._sync()
        self._check()

    def undo(self) -> None:
        if self.doc is not None and self.doc.undo():
            self._sync()
            self._check()

    def redo(self) -> None:
        if self.doc is not None and self.doc.redo():
            self._sync()
            self._check()

    def revert(self) -> None:
        if self.doc is not None:
            self._edited(self.doc.revert)

    def save(self) -> bool:
        if self.doc is None:
            return False
        try:
            self.doc.save()
        except OSError as e:
            self.state.cp_error = f"{self.doc.path.name}: {e.strerror}"
            return False
        self._sync()
        self._check()
        return True

    # Checking: `plan --dry-run` of the campaign as edited, from a scratch copy beside it (paths stay relative
    # to it): its errors placed at their keys, or its points with their values, solver keys and t_stop

    def _check(self) -> None:
        if self.doc is None:
            return
        self.mallard.supersede(CHECK_GROUP)
        if self._check_task is not None:
            self._check_task.cancel()
        self._check_task = self._schedule(self._run_check())

    async def _run_check(self) -> None:
        doc = self.doc
        if doc is None:
            return
        with self.state:
            self.state.cp_checking = True
        edited = doc.edited
        path = doc.path
        scratch = path.with_name(f".{path.stem}.gui-check-{next(self._checks)}.toml")
        token = Mallard.group(CHECK_GROUP)
        try:
            if edited:
                scratch.write_text(doc.text, encoding="utf-8")
            data, err = await asyncio.to_thread(
                self.mallard.campaign, "plan", scratch if edited else path, ["--dry-run"]
            )
        except Superseded:
            return
        except (MallardError, OSError) as e:
            data, err = None, {"errors": [{"message": str(e), "section": None, "key": None}]}
        finally:
            _reset_group(token)
            scratch.unlink(missing_ok=True)
        if doc is not self.doc:
            return
        with self.state:
            s = self.state
            s.cp_checking = False
            if data is None:
                problem = problems(err)[0]
                label = next((x.label for x in doc.sections() if x.id == problem.section), "")
                where = " · ".join(filter(None, (label, problem.key)))
                line = f" (line {problem.line})" if problem.line else ""
                s.cp_problem = {
                    "text": f"{where}: {problem.text}{line}" if where else problem.text + line,
                    "field": problem.text,
                    "section": problem.section,
                    "key": problem.key,
                }
                s.cp_valid = False
            else:
                s.cp_problem = {}
                s.cp_valid = True
                self._plan = data
            s.cp_saved_ok = s.cp_valid and not doc.edited
            self._sync()
            self._show_points()
            if s.cp_valid and s.cp_tab in ("results", "convergence"):
                self.open_tab(s.cp_tab)
        if s.cp_valid and not edited:
            await self._status_now()

    def _refresh_status(self) -> None:
        if self.doc is not None and not self.doc.edited:
            self._schedule(self._status_now())

    async def _status_now(self) -> None:
        doc = self.doc
        if doc is None:
            return
        try:
            data, _ = await asyncio.to_thread(self.mallard.campaign, "status", doc.path)
        except MallardError:
            return
        if data is None or doc is not self.doc or doc.edited:
            return
        with self.state:
            self._status = data
            self._show_points()

    def _show_points(self) -> None:
        s = self.state
        live = self.driver.live() if self.driver is not None and self.driver.running else None
        rows = point_rows(self._status, self._plan, s.cp_axes, live)
        s.cp_points = rows
        c = counts(rows)
        s.cp_counts, s.cp_total = c, len(rows)
        s.cp_done_pct = round(100 * c["done"] / len(rows)) if rows else 0
        if s.cp_point:
            self.pick_point(s.cp_point, keep_side=True)

    # Plan and run

    def _ready(self) -> bool:
        """Saved first: a command reads the file."""
        if self.doc is None:
            return False
        return not self.doc.edited or self.save()

    def plan(self, force: bool = False) -> None:
        if self._ready() and not self.state.cp_busy:
            self._schedule(self._plan_now(force))

    async def _plan_now(self, force: bool) -> None:
        doc = self.doc
        assert doc is not None
        with self.state:
            self.state.cp_busy = "Planning: writing each point's directory …"
            self.state.cp_error = ""
        try:
            data, err = await asyncio.to_thread(self.mallard.campaign, "plan", doc.path, ["--force"] if force else [])
        except MallardError as e:
            data, err = None, {"errors": [{"message": str(e)}]}
        with self.state:
            s = self.state
            s.cp_busy = ""
            if data is None:
                text = problems(err)[0].text
                s.cp_error, s.cp_force = text, "--force" in text
            else:
                self._plan, s.cp_force = data, False
                where = Path(str(data.get("directory", "")))
                where = where.relative_to(doc.path.parent) if where.is_relative_to(doc.path.parent) else where
                self.app.health.toast("Planned", f"{len(data.get('points', []))} points in {where}/")
            self._show_points()
        self._refresh_status()

    def run(self, retry: bool = False, force: bool = False, only: list[str] | None = None) -> None:
        if not self._ready() or (self.driver is not None and self.driver.running):
            return
        s = self.state
        patterns = only if only is not None else [p for p in str(s.cp_only).replace(",", " ").split() if p]
        try:
            concurrency = int(s.cp_concurrency) if str(s.cp_concurrency).strip() else None
        except ValueError:
            s.cp_error = f"concurrency: {s.cp_concurrency!r} is not a whole number"
            return
        assert self.doc is not None
        try:
            self.driver = self.mallard.campaign_driver(self.doc.path, run_args(patterns, retry, concurrency, force))
        except OSError as e:
            s.cp_error = f"mallard campaign run: {e.strerror}"
            return
        s.cp_error, s.cp_force = "", False
        s.cp_driver, self._driver_seen = True, False
        s.cp_driver_cmd = "mallard " + " ".join(self.driver.argv[1:])
        s.cp_driver_log = ""
        self._start_polling()

    def stop(self) -> None:
        """The driver, then every running point of the local launcher through its control socket (a restart and
        the final output, then exit); a scheduler's jobs stay queued."""
        if self.driver is not None:
            self.driver.stop()
        self._schedule(self._stop_points([p for p in self.state.cp_points if p["status"] == "running"]))

    async def _stop_points(self, points: list[dict[str, Any]]) -> None:
        launcher = ((self.doc.data.get("run") or {}) if self.doc else {}).get("launcher", "local")
        failed = []
        if launcher == "local":
            for p in points:
                try:
                    out = await asyncio.to_thread(self.mallard.run, ["ctl", ".", "stop"], Path(p["directory"]), False)
                except MallardError as e:
                    failed.append(f"{p['name']}: {e}")
                    continue
                if out.returncode != 0:
                    failed.append(f"{p['name']}: {out.stderr.strip() or 'ctl stop failed'}")
        with self.state:
            if launcher != "local" and points:
                self.state.cp_error = f"the {launcher} jobs stay queued: cancel them with the scheduler"
            elif failed:
                self.state.cp_error = "; ".join(failed)
            self._poll_once()

    def point_action(self, action: str, name: str) -> None:
        p = next((x for x in self.state.cp_points if x["name"] == name), None)
        if p is None:
            return
        if action == "run":
            self.run(only=[name])
        elif action == "retry":
            self.run(retry=True, only=[name])
        elif action == "stop":
            self._schedule(self._stop_points([p]))
        elif action == "reveal":
            self.reveal(p["directory"])

    def reveal(self, path: str) -> None:
        if self.state.doc_shell:
            self.app.document._shell("reveal", [path])
        else:
            switch.reveal(Path(path))

    def pick_point(self, name: str, keep_side: bool = False) -> None:
        s = self.state
        p = next((x for x in s.cp_points if x["name"] == name), None)
        if p is None:
            s.cp_point, s.cp_point_info = "", {}
            return
        s.cp_point = name
        if not keep_side:
            s.cp_side = "point"
        info = [
            ("status", p["status"]),
            ("attempts", str(p["attempts"])),
            ("step", p["step"] or "–"),
            ("t", p["t"] or "–"),
            ("wall (s)", p["wall"] or "–"),
            ("outcome", p["outcome"] or "–"),
        ]
        if p["reason"]:
            info.append(("reason", p["reason"]))
        if p["job"]:
            info.append(("job", p["job"]))
        if p["continued"]:
            info.append(("continued from", p["continued"]))
        values = [{"k": a, "v": v} for a, v in zip(s.cp_axes, p["values"], strict=False)]
        s.cp_point_info = {**p, "info": [{"k": k, "v": v} for k, v in info], "axis_values": values}
        try:
            text = (Path(p["directory"]) / "mallard.out").read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        s.cp_point_log = "\n".join(text.splitlines()[-200:])

    # Following: the driver's lines and the points' status while anything runs

    def _start_polling(self) -> None:
        if self._poll_task is None or self._poll_task.done():
            self._poll_task = self._schedule(self._poll())

    async def _poll(self) -> None:
        while self.state.page == "campaigns" or (self.driver is not None and self.driver.running):
            await asyncio.sleep(POLL_SECONDS)
            with self.state:
                self._poll_once()
            if self.doc is not None and not self.doc.edited and self._following():
                await self._status_now()

    def _following(self) -> bool:
        return (self.driver is not None and self.driver.running) or bool(self.state.cp_counts.get("running"))

    def _poll_once(self) -> None:
        d = self.driver
        if d is None:
            return
        s = self.state
        s.cp_driver_log = "\n".join(d.log()[-400:])
        if d.running:
            self._show_points()
        elif s.cp_driver:
            s.cp_driver = False
            result, error = d.result(), d.error()
            code = d.returncode
            if result is not None:
                self._status = result
            self._show_points()
            c = s.cp_counts
            title = "Campaign finished" if code == 0 else "Campaign stopped"
            text = f"{c.get('done', 0)} done, {c.get('failed', 0)} failed of {s.cp_total} points"
            if error is not None:
                text = problems(error)[0].text
            elif result is None:
                text = (d.log() or [f"mallard campaign run exited with {code}"])[-1]
            self.app.health.toast(title, text, "info" if code == 0 else "warning")
            self.app.health.notify(title, text, s.cp_file)
            if c.get("done"):
                self.results()

    # Results and convergence

    def results(self) -> None:
        if self._ready() and not self.state.cp_busy:
            self._schedule(self._results_now())

    async def _results_now(self) -> None:
        doc = self.doc
        assert doc is not None
        with self.state:
            self.state.cp_busy = "Reducing the points' monitor files to the QoIs …"
        try:
            data, err = await asyncio.to_thread(self.mallard.campaign, "results", doc.path)
        except MallardError as e:
            data, err = None, {"errors": [{"message": str(e)}]}
        with self.state:
            s = self.state
            s.cp_busy = ""
            if data is None:
                s.cp_res_error = problems(err)[0].text
                return
            s.cp_res_error = ""
            self._results = data
            axes, qois = s.cp_axes, doc.qoi_names()
            s.cp_res = results_table(data, axes, qois)
            numeric = [a for a in axes if any(isinstance(r.get(a), (int, float)) for r in data.get("rows", []))]
            s.cp_res_axes, s.cp_res_qois = numeric, qois
            if s.cp_res_x not in numeric:
                s.cp_res_x = numeric[0] if numeric else ""
            if s.cp_res_y not in qois:
                s.cp_res_y = qois[0] if qois else ""
            if s.cp_res_group and (s.cp_res_group not in axes or s.cp_res_group == s.cp_res_x):
                s.cp_res_group = ""
            self._plot_results()

    def set_results_view(self, which: str, value: str) -> None:
        s = self.state
        s[f"cp_res_{which}"] = value
        if which == "x" and s.cp_res_group == value:
            s.cp_res_group = ""
        self._plot_results()

    def _plot_results(self) -> None:
        s, doc = self.state, self.doc
        data = self._results
        if data is None or doc is None or not s.cp_res_x or not s.cp_res_y:
            s.cp_res_plot = ""
            self.app.exports.remember("campaign", None)
            return
        sampled = (doc.data.get("design") or {}).get("type", "product") != "product"
        axis = next((a for a in doc.axes() if a.get("name") == s.cp_res_x), {})
        series = results_series(data, s.cp_res_x, s.cp_res_y, s.cp_res_group, sampled)
        logx = log_spaced(axis) and all(v > 0 for c in series.curves for v in c.x)
        xlabel, ylabel = axis_label(s.cp_res_x, ""), axis_label(s.cp_res_y, "")
        s.cp_res_plot = line_plot(
            series.curves,
            xlabel,
            ylabel,
            width=520,
            height=260,
            logx=logx,
            markers=[sampled] * len(series.curves),
            errors=series.errors,
            dots=not sampled,
        )
        styles = ["points" if sampled else ""] * len(series.curves)
        self.app.exports.remember("campaign", PlotSpec(series.curves, xlabel, ylabel, s.cp_res_y, styles))

    def convergence(self) -> None:
        if self._ready() and not self.state.cp_busy:
            self._schedule(self._convergence_now())

    async def _convergence_now(self) -> None:
        doc = self.doc
        assert doc is not None
        s = self.state
        args = []
        if s.cp_conv_axis:
            args += ["--axis", s.cp_conv_axis]
        if str(s.cp_conv_order).strip():
            args += ["--order", str(s.cp_conv_order).strip()]
        with self.state:
            s.cp_busy = "Grid convergence of each group (mallard post convergence) …"
        try:
            data, err = await asyncio.to_thread(self.mallard.campaign, "convergence", doc.path, args)
        except MallardError as e:
            data, err = None, {"errors": [{"message": str(e)}]}
        with self.state:
            s.cp_busy = ""
            if data is None:
                s.cp_conv_error, s.cp_conv = problems(err)[0].text, []
                s.cp_conv_plot = ""
                return
            self._convergence = data
            s.cp_conv_error = ""
            s.cp_conv = convergence_rows(data)
            first = next((g for g in s.cp_conv if g["quantities"]), None)
            if first:  # a quantity that converges, before one the same on every grid
                first = {**first, "quantities": sorted(first["quantities"], key=lambda q: not q["order"])}
            pick = s.cp_conv_pick or {}
            if first and not any(
                g["label"] == pick.get("label") and any(q["name"] == pick.get("q") for q in g["quantities"])
                for g in s.cp_conv
            ):
                pick = {"label": first["label"], "q": first["quantities"][0]["name"]}
            self.pick_convergence(pick.get("label", ""), pick.get("q", ""))

    def pick_convergence(self, label: str, quantity: str) -> None:
        s = self.state
        s.cp_conv_pick = {"label": label, "q": quantity}
        if self._convergence is None or not label:
            s.cp_conv_plot = ""
            return
        curves, markers = convergence_series(self._convergence, label, quantity)
        axis = str(self._convergence.get("axis", "h"))
        xlabel, ylabel = axis_label(axis, ""), axis_label(quantity, "")
        s.cp_conv_plot = line_plot(curves, xlabel, ylabel, width=420, height=240, markers=markers, dots=True)
        styles = ["points" if m else "" for m in markers]
        self.app.exports.remember("convergence", PlotSpec(curves, xlabel, ylabel, f"{quantity} · {label}", styles))

    def open_tab(self, tab: str) -> None:
        s = self.state
        s.cp_tab = tab
        if tab == "results" and self._results is None and self.doc is not None and s.cp_counts.get("done"):
            self.results()
        if tab == "convergence" and self.doc is not None:
            kinds = [str(a.get("name")) for a in self.doc.axes() if a.get("kind", "parameter") != "parameter"]
            s.cp_conv_axes = kinds
            if s.cp_conv_axis not in kinds:
                s.cp_conv_axis = kinds[0] if len(kinds) == 1 else ""
            if self._convergence is None and kinds and s.cp_counts.get("done", 0) >= 2:
                self.convergence()

    def _schedule(self, coro: Any) -> asyncio.Task[None]:
        task: asyncio.Task[None] = asyncio.ensure_future(coro)
        self.app._tasks.add(task)
        task.add_done_callback(self.app._tasks.discard)
        return task

    def close(self) -> None:
        """The page's driver is left running: its points are followed again when the campaign is reopened."""
        for task in (self._poll_task, self._check_task):
            if task is not None:
                with contextlib.suppress(Exception):
                    task.cancel()

    # Layout

    def layout(self) -> None:
        self._left()
        self._center()
        self._right()

    def _left(self) -> None:
        with html.Div(classes="panel"):
            splitter("campaigns-left", "the campaign list", minimum=180, maximum=640)
            with html.Div(classes="panel-head"):
                html.Span("Campaigns")
                html.Button(
                    v_html="icons.plus",
                    classes="icon-btn",
                    title="New campaign of this case",
                    aria_label="New campaign",
                    click="cp_new = !cp_new",
                    disabled=("!!cp_unsupported",),
                    style="margin-left: auto",
                )
            with html.Div(classes="scroll", style=list_style("campaigns-list", "28%")):
                with html.Div(classes="cp-new", v_if="cp_new"):
                    html.Input(
                        v_model=("cp_new_name",),
                        aria_label="campaign file name",
                        classes="mono",
                        keydown_enter=(self.new_file, "[cp_new_name]"),
                    )
                    html.Button("Create", classes="btn primary", click=(self.new_file, "[cp_new_name]"))
                with html.Div(
                    v_for="f in cp_files",
                    key="f.name",
                    classes=("['tree-row', {sel: f.name === cp_file}]",),
                    tabindex="0",
                    role="option",
                    click="trigger('cp_open', [f.name])",
                    keydown_enter="trigger('cp_open', [f.name])",
                ):
                    html.Span(v_html="icons.campaigns", classes="ticon")
                    html.Span("{{ f.name }}", classes="tlabel mono")
                    html.Span("{{ f.name === cp_file && cp_edited ? 'edited' : '' }}", classes="tval")
                html.Div(
                    "No campaign files in the project: + makes one of this case.",
                    classes="notice",
                    v_if="!cp_files.length && !cp_new",
                )
            list_splitter("campaigns-list", "the campaign list")
            with html.Div(classes="panel-head", v_if="cp_file"):
                html.Span("Campaign")
                html.Span("{{ cp_checking ? 'checking …' : cp_valid ? 'valid' : 'errors' }}", classes="mono")
            with html.Div(classes="scroll cp-tree", v_if="cp_file", role="tree", aria_label="Campaign sections"):
                with html.Div(
                    v_for="n in cp_tree",
                    key="n.id",
                    classes=("['tree-row', {sel: n.id === cp_sel, child: n.child}]",),
                    style=("n.child ? 'padding-left: 28px' : ''",),
                    tabindex="0",
                    role="treeitem",
                    click="trigger('cp_select', [n.id])",
                    keydown_enter="trigger('cp_select', [n.id])",
                ):
                    html.Span(v_html=("icons[" + _icon_expr() + "]",), classes="ticon")
                    html.Span("{{ n.label }}", classes="tlabel")
                    html.Span("{{ n.note }}", classes=("['tval', {bad: n.bad}]",), title=("n.note",))
                    with html.Span(classes="tend"):
                        html.Button(
                            v_html="icons.plus",
                            v_if="n.id === 'axes' || n.id === 'qois'",
                            classes="icon-btn tadd",
                            title=("n.id === 'axes' ? 'Add an axis' : 'Add a quantity of interest'",),
                            aria_label=("n.id === 'axes' ? 'Add an axis' : 'Add a quantity of interest'",),
                            __events=[("click_stop", "click.stop")],
                            click_stop=(self.add, "[n.id === 'axes' ? 'axis' : 'qoi']"),
                        )
                        html.Span(classes="dot err", v_if="n.bad", title="Mallard reports an error here")

    def _center(self) -> None:
        with html.Div(classes="center cp-center"):
            empty_state(
                "campaigns",
                "No campaign open",
                "A campaign runs this case at many points of a parameter space: axes, a design, the runs and the "
                "quantities to keep, in one file that mallard campaign plans, runs and reduces.",
                "!cp_file && !cp_unsupported",
                ("New campaign", "plus", "cp_new = true"),
            )
            empty_state("campaigns", "Campaigns need a newer Mallard", "{{ cp_unsupported }}", "cp_unsupported")
            with html.Div(classes="run-head", v_if="cp_file"):
                html.Span(v_html="icons.campaigns", classes="ticon")
                html.Span("{{ cp_file }}", classes="name")
                html.Span("edited", classes="tag", v_if="cp_edited")
                for status in ("done", "running", "pending", "failed"):
                    html.Span(
                        f"{{{{ cp_counts.{status} }}}} {status}",
                        classes=f"pill {'finished' if status == 'done' else status}",
                        v_if=f"cp_counts.{status}",
                    )
                html.Div(classes="grow")
                html.Button(
                    v_html="icons.undo", classes="icon-btn", title="Undo", click=self.undo, disabled=("!cp_can_undo",)
                )
                html.Button(
                    v_html="icons.redo", classes="icon-btn", title="Redo", click=self.redo, disabled=("!cp_can_redo",)
                )
                with html.Button(classes="btn", click=self.save, disabled=("!cp_edited",), title="Write the file"):
                    html.Span("Save")
                with html.Button(
                    classes="btn",
                    click=self.plan,
                    disabled=("!cp_valid || cp_driver || !!cp_busy",),
                    title="Save, then write every point's directory (input.toml, point.json, links to the base files); "
                    "runs nothing",
                ):
                    html.Span(v_html="icons.queue")
                    html.Span("Plan")
                with html.Button(
                    classes="btn primary",
                    click=self.run,
                    v_if="!cp_driver",
                    disabled=("!cp_valid || !!cp_busy",),
                    title="Save, then run the points that are not done, [run] concurrency at a time; points done are "
                    "left alone, points still running are followed",
                ):
                    html.Span(v_html="icons.play")
                    html.Span(
                        "{{ (cp_counts.done || cp_counts.failed) && (cp_counts.pending || cp_counts.failed) "
                        "? 'Resume' : 'Run' }}"
                    )
                with html.Button(
                    classes="btn danger",
                    click=self.stop,
                    v_if="cp_driver || cp_counts.running",
                    title="Stop the driver and the running points (each writes a restart and its final output)",
                ):
                    html.Span(v_html="icons.stop")
                    html.Span("Stop")
            with html.Div(classes="progress", v_if="cp_file"):
                html.Div(style=("{width: cp_done_pct + '%'}",))
            with html.Div(classes="cp-status", v_if="cp_file"):
                html.Span(
                    "{{ cp_problem.text }}",
                    classes="cp-err mono",
                    v_if="cp_problem.text",
                    role="alert",
                    click=("cp_problem.section && trigger('cp_select', [cp_problem.section])"),
                    title="Show where",
                )
                html.Span(
                    "{{ cp_total }} point{{ cp_total === 1 ? '' : 's' }} · {{ cp_done_pct }}% done",
                    classes="mono muted",
                    v_if="!cp_problem.text",
                )
                html.Span("{{ cp_busy }}", classes="muted", v_if="cp_busy")
                html.Span("{{ cp_error }}", classes="cp-err", v_if="cp_error", role="alert")
                html.Button(
                    "Start them afresh",
                    classes="btn danger",
                    v_if="cp_force",
                    click=(self.plan, "[true]"),
                    title="--force: move each changed point's directory aside (NAME.<date>-<time>) and plan it anew",
                )
                html.Div(classes="grow")
                with html.Label(classes="chip", v_if="!cp_driver", title="Only the points whose names match"):
                    html.Span("only")
                    html.Input(
                        v_model=("cp_only",),
                        placeholder="name*",
                        aria_label="only the points matching",
                        classes="mono cp-small",
                    )
                with html.Label(classes="chip", v_if="!cp_driver", title="Points at a time (default: [run])"):
                    html.Span("at a time")
                    html.Input(
                        v_model=("cp_concurrency",),
                        placeholder="[run]",
                        aria_label="concurrency",
                        classes="mono cp-tiny",
                    )
                html.Button(
                    "Retry failed",
                    classes="btn",
                    v_if="!cp_driver && cp_counts.failed",
                    click=(self.run, "[true]"),
                    title="--retry: run again the points that failed every attempt",
                )
            with html.Div(classes="tabs", role="tablist", v_if="cp_file"):
                for key, label in TABS:
                    html.Button(
                        label,
                        classes=(f"cp_tab === '{key}' ? 'tab on' : 'tab'",),
                        role="tab",
                        click=(self.open_tab, f"['{key}']"),
                    )
                html.Button(
                    "Driver log",
                    classes=("cp_tab === 'log' ? 'tab on' : 'tab'",),
                    role="tab",
                    v_if="cp_driver_cmd",
                    click=(self.open_tab, "['log']"),
                )
            self._points()
            self._results_tab()
            self._convergence_tab()
            with html.Div(v_if="cp_file && cp_tab === 'toml'", classes="textview"):
                with html.Div(classes="toml-editor"):
                    html.Div(classes="toml-under", aria_hidden="true")
                    html.Textarea(v_model=("cp_text",), spellcheck="false", wrap="off", aria_label="campaign file")
                with html.Div(classes="textbar"):
                    html.Span("{{ cp_text_error }}", style="color: var(--m-danger)", classes="mono grow")
                    html.Span("edits keep comments and layout", classes="muted", v_if="!cp_text_error")
                    html.Button("Revert", classes="btn", click=self.revert)
                    html.Button("Apply", classes="btn primary", click=(self.apply_text, "[cp_text]"))
            with html.Div(v_if="cp_file && cp_tab === 'log'", classes="textview"):
                html.Div("$ {{ cp_driver_cmd }}", classes="prop-foot")
                html.Pre("{{ cp_driver_log || 'waiting for the driver …' }}", classes="log")

    def _points(self) -> None:
        empty_state(
            "queue",
            "No points",
            "The campaign as it stands has no points: fix the error above, or add an axis.",
            "cp_file && cp_tab === 'points' && !cp_points.length",
        )
        with html.Div(classes="scroll", v_if="cp_file && cp_tab === 'points' && cp_points.length"):
            with html.Table(classes="ftable cp-points"):
                with html.Thead(), html.Tr():
                    html.Th("point")
                    html.Th("{{ a }}", v_for="a in cp_axes", key="a", classes="num mono")
                    html.Th("status")
                    html.Th("progress", classes="cp-prog-col")
                    html.Th("attempts", classes="num")
                    html.Th("t", classes="num")
                    html.Th("wall (s)", classes="num")
                    html.Th("outcome")
                with html.Tbody():
                    with html.Tr(
                        v_for="p in cp_points",
                        key="p.name",
                        classes=("{sel: p.name === cp_point}",),
                        tabindex="0",
                        click="trigger('cp_point', [p.name])",
                        keydown_enter="trigger('cp_point', [p.name])",
                        title=("p.reason || p.directory",),
                        **context_menu(
                            POINT_MENU,
                            "trigger('cp_point_action', [$event.detail, p.name])",
                            label="'Actions for ' + p.name",
                        ),
                    ):
                        html.Td("{{ p.name }}", classes="mono")
                        html.Td(
                            "{{ p.values[i] }}",
                            v_for="(a, i) in cp_axes",
                            key="a",
                            classes="num mono",
                        )
                        with html.Td():
                            html.Span(
                                "{{ p.status }}",
                                classes=("['pill', p.status === 'done' ? 'finished' : p.status]",),
                            )
                        with html.Td(classes="cp-prog-col"):
                            with html.Div(classes="cp-bar"):
                                html.Div(
                                    classes=("['cp-fill', p.status]",),
                                    style=("{width: p.progress + '%'}",),
                                )
                        html.Td("{{ p.attempts || '' }}", classes="num mono")
                        html.Td("{{ p.t }}", classes="num mono")
                        html.Td("{{ p.wall }}", classes="num mono")
                        html.Td("{{ p.outcome }}", classes="mono muted")

    def _results_tab(self) -> None:
        with html.Div(v_if="cp_file && cp_tab === 'results'", classes="cp-tabbody"):
            with html.Div(classes="toolbar cp-toolbar"):
                for which, label, options in (
                    ("y", "QoI", "cp_res_qois"),
                    ("x", "over", "cp_res_axes"),
                ):
                    with html.Label(classes="chip"):
                        html.Span(label)
                        with html.Select(
                            aria_label=label, change=(self.set_results_view, f"['{which}', $event.target.value]")
                        ):
                            html.Option(
                                "{{ o }}",
                                v_for=f"o in {options}",
                                key="o",
                                value=("o",),
                                selected=(f"o === cp_res_{which}",),
                            )
                with html.Label(classes="chip", v_if="cp_axes.length > 1"):
                    html.Span("one curve per")
                    with html.Select(
                        aria_label="group by", change=(self.set_results_view, "['group', $event.target.value]")
                    ):
                        html.Option("–", value="", selected=("!cp_res_group",))
                        html.Option(
                            "{{ a }}",
                            v_for="a in cp_axes.filter(a => a !== cp_res_x)",
                            key="a",
                            value=("a",),
                            selected=("a === cp_res_group",),
                        )
                html.Div(classes="grow")
                html.Span("{{ cp_res.file ? cp_res.file.split('/').pop() : '' }}", classes="mono muted")
                with html.Button(
                    classes="btn",
                    click=self.results,
                    disabled=("!cp_valid || !!cp_busy",),
                    title="mallard campaign results: every finished point's QoIs, written to the results table",
                ):
                    html.Span(v_html="icons.refresh")
                    html.Span("Compute")
            html.Div("{{ cp_res_error }}", classes="notice check-error", v_if="cp_res_error")
            empty_state(
                "analysis",
                "No results yet",
                "Results reduce each finished point's monitor files to the campaign's quantities of interest: "
                "one row per point, with a 95% interval for each mean.",
                "!cp_res.rows && !cp_res_error",
                ("Compute", "refresh", self.results),
            )
            with html.Div(classes="plot cp-plot", v_if="cp_res.rows && cp_res_plot"):
                with html.Div(classes="plot-head"):
                    html.Span("{{ cp_res_y }} over {{ cp_res_x }}")
                    self.app.exports.buttons("campaign", "#cp-res-plot")
                html.Div(
                    v_html="cp_res_plot",
                    id="cp-res-plot",
                    **self.app.exports.plot_menu("campaign", "#cp-res-plot", classes="cp-svg"),
                )
            with html.Div(classes="scroll", v_if="cp_res.rows"):
                with html.Table(classes="ftable cp-results"):
                    with html.Thead(), html.Tr():
                        html.Th("{{ c }}", v_for="(c, i) in cp_res.columns", key="i", classes=("i ? 'num' : ''",))
                    with html.Tbody():
                        with html.Tr(
                            v_for="r in cp_res.rows",
                            key="r.name",
                            classes=("{sel: r.name === cp_point}",),
                            click="trigger('cp_point', [r.name])",
                        ):
                            html.Td(
                                "{{ c }}",
                                v_for="(c, i) in r.cells",
                                key="i",
                                classes=("['mono', i ? 'num' : '']",),
                            )

    def _convergence_tab(self) -> None:
        with html.Div(v_if="cp_file && cp_tab === 'convergence'", classes="cp-tabbody"):
            empty_state(
                "analysis",
                "No refinement axis",
                "A convergence study needs an axis of kind mesh (relative cell sizes) or time (relative time steps): "
                "it gives the observed order, extrapolated value and GCI of each QoI.",
                "!cp_conv_axes.length",
                ("Add an axis", "plus", (self.add, "['axis']")),
            )
            with html.Div(classes="toolbar cp-toolbar", v_if="cp_conv_axes.length"):
                with html.Label(classes="chip"):
                    html.Span("axis")
                    with html.Select(v_model=("cp_conv_axis",), aria_label="refinement axis"):
                        html.Option("{{ a }}", v_for="a in cp_conv_axes", key="a", value=("a",))
                with html.Label(classes="chip", title="The design order to compare with; default: the scheme's"):
                    html.Span("design order")
                    html.Input(
                        v_model=("cp_conv_order",),
                        placeholder="the scheme's",
                        aria_label="design order",
                        classes="mono cp-small",
                    )
                html.Div(classes="grow")
                with html.Button(
                    classes="btn",
                    click=self.convergence,
                    disabled=("!cp_valid || !!cp_busy",),
                    title="mallard campaign convergence: mallard post convergence of each group of finished points",
                ):
                    html.Span(v_html="icons.refresh")
                    html.Span("Compute")
            html.Div("{{ cp_conv_error }}", classes="notice check-error", v_if="cp_conv_error")
            empty_state(
                "analysis",
                "Not computed",
                "Compute runs the study on each group of finished points that differ only in the refinement axis.",
                "cp_conv_axes.length && !cp_conv.length && !cp_conv_error",
                compact=True,
            )
            with html.Div(classes="cp-conv", v_if="cp_conv.length"):
                with html.Div(classes="scroll"):
                    with html.Div(v_for="g in cp_conv", key="g.label", classes="cp-group"):
                        with html.Div(classes="group-head"):
                            html.Span("{{ g.group }}")
                            html.Span(
                                "{{ g.points.length }} points · sizes {{ g.sizes }}",
                                classes="note",
                            )
                            html.Span(
                                "{{ g.status }}", classes=("['pill', g.status === 'ok' ? 'finished' : g.status]",)
                            )
                        html.Div("{{ g.error }}", classes="notice", v_if="g.error")
                        with html.Table(classes="ftable", v_if="g.quantities.length"):
                            with html.Thead(), html.Tr():
                                for h, cls in (
                                    ("qoi", ""),
                                    ("finest", "num"),
                                    ("extrapolated", "num"),
                                    ("order", "num"),
                                    ("GCI", "num"),
                                    ("behavior", ""),
                                    ("status", ""),
                                ):
                                    html.Th(h, classes=cls)
                            with html.Tbody():
                                with html.Tr(
                                    v_for="q in g.quantities",
                                    key="q.name",
                                    classes=("{sel: cp_conv_pick.label === g.label && cp_conv_pick.q === q.name}",),
                                    click="trigger('cp_conv_pick', [g.label, q.name])",
                                    title=("q.verdict",),
                                ):
                                    html.Td("{{ q.name }}", classes="mono")
                                    for k in ("finest", "extrapolated", "order", "gci"):
                                        html.Td(f"{{{{ q.{k} }}}}", classes="num mono")
                                    html.Td("{{ q.behavior }}", classes="mono muted")
                                    html.Td("{{ q.status }}", classes=("['mono', q.status === 'ok' ? 'okc' : 'err']",))
                        with html.Div(classes="cp-verdicts"):
                            html.Div(
                                "{{ q.name }}: {{ q.verdict }}",
                                v_for="q in g.quantities.filter(q => q.verdict)",
                                key="q.name",
                            )
                            html.Div("note: {{ n }}", v_for="(n, i) in g.notes", key="i", classes="muted")
                with html.Div(classes="plot cp-plot", v_if="cp_conv_plot"):
                    with html.Div(classes="plot-head"):
                        html.Span("{{ cp_conv_pick.q }} · {{ cp_conv_pick.label }}")
                        self.app.exports.buttons("convergence", "#cp-conv-plot")
                    html.Div(
                        v_html="cp_conv_plot",
                        id="cp-conv-plot",
                        **self.app.exports.plot_menu("convergence", "#cp-conv-plot", classes="cp-svg"),
                    )
                    html.Div(
                        "The values over the refinement axis, and the extrapolated value at zero.",
                        classes="notice",
                    )

    def _right(self) -> None:
        with html.Div(classes="panel right"):
            splitter("campaigns-right", "the properties panel", edge="start", minimum=260, maximum=760)
            with html.Div(classes="tabs", v_if="cp_file"):
                html.Button(
                    "Properties", classes=("cp_side === 'props' ? 'tab on' : 'tab'",), click="cp_side = 'props'"
                )
                html.Button(
                    "Point",
                    classes=("cp_side === 'point' ? 'tab on' : 'tab'",),
                    click="cp_side = 'point'",
                    disabled=("!cp_point",),
                )
            empty_state(
                "sliders",
                "Properties",
                "The selected section of the campaign file: its keys, checked by Mallard as you type.",
                "!cp_file",
                compact=True,
            )
            with html.Div(classes="cp-side", v_if="cp_file && cp_side === 'props'"):
                self._properties()
            with html.Div(classes="cp-side", v_if="cp_file && cp_side === 'point' && cp_point"):
                self._point()

    def _properties(self) -> None:
        with html.Div(classes="prop-title"):
            html.Span("{{ cp_title }}", classes="name")
            html.Div(classes="grow")
            html.A(
                "Reference",
                href=("cp_docs",),
                target="_blank",
                rel="noopener",
                classes="cp-link",
                v_if="cp_docs",
                title="This section of Mallard's campaign guide",
            )
            html.Button(
                v_html="icons.copy",
                classes="icon-btn",
                v_if="cp_sel.includes(':')",
                title="Duplicate",
                aria_label="Duplicate",
                click=self.duplicate,
            )
            html.Button(
                v_html="icons.trash",
                classes="icon-btn",
                v_if="cp_sel.includes(':')",
                title="Delete",
                aria_label="Delete",
                click=self.remove,
            )
        with html.Div(classes="scroll"):
            with html.Div(classes="prow", v_if="cp_sel === 'continuation'"):
                html.Div("enabled", classes="plabel")
                with html.Div(classes="pval"), html.Label(classes="pbool"):
                    html.Input(
                        type="checkbox",
                        aria_label="continuation",
                        checked=("cp_continuation",),
                        change=(self.set_continuation, "[$event.target.checked]"),
                    )
                    html.Span("start each point from its nearest point's final state")
            with html.Div(classes="prow", v_if="cp_mode"):
                html.Div("points", classes="plabel")
                with html.Div(classes="pval cp-seg", role="radiogroup", aria_label="values or range"):
                    for mode, label in (("values", "list of values"), ("range", "range")):
                        html.Button(
                            label,
                            classes=(f"cp_mode === '{mode}' ? 'on' : ''",),
                            role="radio",
                            aria_checked=(f"String(cp_mode === '{mode}')",),
                            __properties=[("aria_checked", "aria-checked")],
                            click=(self.set_mode, f"['{mode}']"),
                        )
            html.Div(
                "The axes of the campaign: each a parameter or a refinement (mesh or time). + adds one.",
                classes="notice",
                v_if="cp_sel === 'axes'",
            )
            html.Div(
                "The quantities each run is reduced to: a column of the results table each. + adds one.",
                classes="notice",
                v_if="cp_sel === 'qois'",
            )
            html.Div(
                "Off: every point starts from the base input's initial state.",
                classes="notice",
                v_if="cp_sel === 'continuation' && !cp_continuation",
            )
            with html.Div(v_if="cp_sel !== 'continuation' || cp_continuation"):
                with html.Div(
                    v_for="f in cp_rows",
                    key="f.key",
                    classes=("['prow', {error: !!f.error, unread: !!f.off, cp_pairs: f.kind === 'pairs'}]",),
                    mouseenter="cp_help = f",
                    focusin="cp_help = f",
                ):
                    html.Div(
                        "{{ f.key }}",
                        classes=("['plabel', 'mono', {req: f.required}]",),
                        title=("f.off || f.help",),
                    )
                    with html.Div(classes="pval"):
                        with html.Select(
                            v_if="f.kind === 'select'",
                            aria_label=("f.key",),
                            change="trigger('cp_set', [f.key, $event.target.value])",
                        ):
                            html.Option(
                                "{{ f.default ? f.default + ' (default)' : '–' }}",
                                value="",
                                selected=("!f.set",),
                            )
                            html.Option(
                                "{{ c }}",
                                v_for="c in f.choices",
                                key="c",
                                value=("c",),
                                selected=("f.set && c === f.value",),
                            )
                        with html.Label(v_if="f.kind === 'bool'", classes=("['pbool', {dim: !f.set}]",)):
                            html.Input(
                                type="checkbox",
                                aria_label=("f.key",),
                                checked=("f.value === 'true'",),
                                change="trigger('cp_set', [f.key, String($event.target.checked)])",
                            )
                            html.Span("{{ f.set ? f.value : f.default + ' (default)' }}")
                        with html.Div(v_if="f.kind === 'pairs'", classes="cp-pairs"):
                            with html.Div(v_for="(p, i) in f.pairs", key="i", classes="cp-pair"):
                                html.Input(
                                    value=("p.k",),
                                    aria_label=("f.key + ' key ' + (i + 1)",),
                                    classes="mono",
                                    list="cp-keys",
                                    placeholder="physics.mu",
                                    change=(
                                        "trigger('cp_pairs', [f.key, f.pairs.map((q, j) => j === i ? "
                                        "{k: $event.target.value, v: q.v} : q)])"
                                    ),
                                    keydown_enter="$event.target.blur()",
                                )
                                html.Input(
                                    value=("p.v",),
                                    aria_label=("f.key + ' value ' + (i + 1)",),
                                    classes="mono",
                                    placeholder="0.2 / Re",
                                    change=(
                                        "trigger('cp_pairs', [f.key, f.pairs.map((q, j) => j === i ? "
                                        "{k: q.k, v: $event.target.value} : q)])"
                                    ),
                                    keydown_enter="$event.target.blur()",
                                )
                                html.Button(
                                    v_html="icons.x",
                                    classes="icon-btn",
                                    title="Remove",
                                    aria_label=("'Remove ' + p.k",),
                                    click="trigger('cp_pairs', [f.key, f.pairs.filter((q, j) => j !== i)])",
                                )
                            with html.Button(classes="btn cp-addpair", click=(self.add_pair, "[f.key]")):
                                html.Span(v_html="icons.plus")
                                html.Span("{{ f.key === 'set' ? 'Add a solver key' : 'Add a weight' }}")
                        html.Input(
                            v_if="!['select', 'bool', 'pairs'].includes(f.kind)",
                            value=("f.value",),
                            placeholder=("f.default || (f.required ? 'required' : '')",),
                            aria_label=("f.key",),
                            title=("f.off || f.value || f.default",),
                            classes="mono",
                            change="trigger('cp_set', [f.key, $event.target.value])",
                            keydown_enter="$event.target.blur()",
                        )
                    html.Div("{{ f.error }}", classes="perr", v_if="f.error")
                    html.Div("{{ f.off }}", classes="perr cp-off", v_if="f.off && f.set")
            with html.Datalist(id="cp-keys"):
                html.Option(v_for="k in cp_keys", key="k", value=("k",))
        with html.Div(classes="key-help", v_if="cp_help && cp_help.key", aria_live="polite"):
            html.Div("{{ cp_help.key }}", classes="kh-head kh-path mono")
            with html.Div(classes="kh-body"):
                html.Div("{{ cp_help.help }}", classes="kh-desc")
                html.Div("default: {{ cp_help.default }}", classes="kh-desc muted", v_if="cp_help.default")
                html.Div("{{ cp_help.off }}", classes="kh-desc muted", v_if="cp_help.off")

    def _point(self) -> None:
        with html.Div(classes="prop-title"):
            html.Span("{{ cp_point }}", classes="name mono")
            html.Span(
                "{{ cp_point_info.status }}",
                classes=("['pill', cp_point_info.status === 'done' ? 'finished' : cp_point_info.status]",),
            )
            html.Div(classes="grow")
            html.Button(
                v_html="icons.folder",
                classes="icon-btn",
                title="Show the point's directory",
                aria_label="Show the point's directory",
                click="trigger('cp_point_action', ['reveal', cp_point])",
            )
        with html.Div(classes="progress"):
            html.Div(style=("{width: (cp_point_info.progress || 0) + '%'}",))
        with html.Div(classes="scroll"):
            with html.Div(classes="group-head"):
                html.Span("AXES")
            with html.Div(v_for="v in cp_point_info.axis_values", key="v.k", classes="prow"):
                html.Div("{{ v.k }}", classes="plabel mono")
                html.Div("{{ v.v || '–' }}", classes="pval ro")
            with html.Div(classes="group-head"):
                html.Span("RUN")
            with html.Div(v_for="v in cp_point_info.info", key="v.k", classes="prow"):
                html.Div("{{ v.k }}", classes="plabel")
                html.Div("{{ v.v }}", classes="pval ro", title=("v.v",))
            with html.Div(classes="group-head", v_if="(cp_point_info.settings || []).length"):
                html.Span("SOLVER KEYS")
                html.Span("point.json", classes="note mono")
            with html.Div(v_for="v in cp_point_info.settings || []", key="v.k", classes="prow"):
                html.Div("{{ v.k }}", classes="plabel mono", title=("v.k",))
                html.Div("{{ v.v }}", classes="pval ro", title=("v.v",))
            with html.Div(classes="group-head"):
                html.Span("OUTPUT")
                html.Span("mallard.out", classes="note mono")
            html.Pre("{{ cp_point_log }}", classes="log cp-log", v_if="cp_point_log")
            html.Div("Nothing printed yet.", classes="notice", v_if="!cp_point_log")
        with html.Div(classes="actions"):
            html.Div(classes="grow")
            with html.Button(
                classes="btn danger",
                v_if="cp_point_info.status === 'running'",
                click="trigger('cp_point_action', ['stop', cp_point])",
                title="mallard ctl stop: a restart and the final output, then exit",
            ):
                html.Span(v_html="icons.stop")
                html.Span("Stop")
            with html.Button(
                classes="btn",
                v_if="cp_point_info.status === 'failed'",
                disabled=("cp_driver",),
                click="trigger('cp_point_action', ['retry', cp_point])",
                title="run --only this point --retry, from its newest restart",
            ):
                html.Span(v_html="icons.restart")
                html.Span("Retry")
            with html.Button(
                classes="btn primary",
                v_if="['pending', 'waiting'].includes(cp_point_info.status)",
                disabled=("cp_driver || !cp_valid",),
                click="trigger('cp_point_action', ['run', cp_point])",
                title="run --only this point",
            ):
                html.Span(v_html="icons.play")
                html.Span("Run this point")


def _icon_expr() -> str:
    return "{" + ", ".join(f"{k}: '{v}'" for k, v in SECTION_ICONS.items()) + "}[n.kind]"


def _reset_group(token: Any) -> None:
    from ..mallard import _GROUP

    _GROUP.reset(token)

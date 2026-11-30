"""The expression builder: an expression field's text with pickers for the key's variables and the language's
functions and constants (from `mallard list expressions`), beside a live preview evaluated by `mallard expression
eval`. The preview follows the variables the expression uses: a number, a line, a color map, then a color map over
two of them with sliders for the rest. x, y and z range over the mesh's bounding box and t over [0, t_stop].
"""

from __future__ import annotations

import asyncio
import contextlib
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trame.widgets import html

from .. import expression_preview as xp
from ..export import PlotSpec
from ..figstyle import THEMES, save_figure
from ..input_doc import display_value
from ..mallard import Mallard, MallardError, Superseded
from ..plots import Curve, axis_label, fmt
from ..session import catalog_path
from ..units import dimension_of, si_unit
from .dropdown import dropdown
from .image_export import ImageRequest, Target

if TYPE_CHECKING:
    from .app import App

DEBOUNCE = 0.3  # s of no typing before the preview is evaluated
GROUP = "expression-preview"
CLOSED: dict[str, Any] = {"open": False}
ARGS = ("x", "y", "z")
SIGNATURE = re.compile(r"^\s*(\w+)\(([^)]*)\)\s*:")  # a description that opens with its own signature


class ExpressionBuilder:
    def __init__(self, app: App) -> None:
        self.app = app
        self.state = app.state
        self.state.xb = dict(CLOSED)
        self.state.xb_lang = {"functions": [], "constants": []}
        self.state.xb_q = ""
        self.state.xb_kinds = KINDS
        self.state.xb_edit = ""  # the editor's text: the page's own as it is typed, the server's on opening
        self._task: asyncio.Future[None] | None = None
        self._plot: xp.Plot | None = None
        self._ranges: dict[str, list[float]] = {}
        server = app.server
        for name, fn in (
            ("xb_text", self.edit),
            ("xb_comp", self.component),
            ("xb_axis", self.axis),
            ("xb_range", self.set_range),
            ("xb_slider", self.slider),
            ("xb_apply", self.apply),
            ("xb_close", self.close),
        ):
            server.trigger(name)(fn)
        self.state.change("theme")(self._theme_changed)
        app.images.register_plot("expression-line", self._line_spec, self._export_dir, "the expression's plot")
        app.images.register(
            "expression-map",
            Target("plot", "the expression's color map", True, self._map_name, self._write_map),
        )

    @property
    def session(self) -> Any:
        return self.app.session

    # Opening and editing

    def open(self, path: str, comp: int = 0) -> None:
        """The builder for the key at `path`, with the text its field holds (a vector's: on component `comp`)."""
        ses = self.session
        info = ses.info(path)
        if info is None:
            return
        variables = info.variables_for(ses.case_dim) or []
        value = ses.doc.get(path) if ses.doc.has(path) else None
        row = self._row(path)
        labels = list((row.get("vector") or {}).get("labels") or [])
        if labels:
            texts = [display_value(v) for v in value] if isinstance(value, list) else [""] * len(labels)
            texts = (texts + [""] * len(labels))[: len(labels)]
        else:
            texts = [display_value(value) if value is not None else ""]
        comp = min(max(int(comp), 0), len(texts) - 1)
        if not self.state.xb_lang["functions"]:
            with contextlib.suppress(MallardError, OSError):
                lang = ses.mallard.list_expressions() or {}
                self.state.xb_lang = {
                    "functions": [_function(f) for f in lang.get("functions") or []],
                    "constants": [_constant(c) for c in lang.get("constants") or []],
                }
        self._ranges = self._default_ranges(variables)
        self._plot = None
        self.state.xb_q = ""
        found = dimension_of(info.dimension)
        unit = "" if ses.nondimensional or not found else si_unit(found[1])
        self.state.xb = {
            "open": True,
            "path": path,
            "key": catalog_path(path),
            "leaf": path.rsplit(".", 1)[-1],
            "variables": variables,
            "unit": unit,
            "labels": labels,
            "comp": comp,
            "texts": texts,
            "text": texts[comp],
            "used": [],
            "kind": "",
            "axes": [],
            "sliders": {},
            "ranges": self._ranges,
            "value": "",
            "svg": "",
            "error": "",
            "busy": False,
        }
        self._seed(texts[comp])
        self._schedule(0)

    def _seed(self, text: str) -> None:
        self.state.xb_edit = text

    def _row(self, path: str) -> dict[str, Any]:
        props = self.state.props or {}
        for g in props.get("groups") or []:
            for r in g.get("rows") or []:
                if r.get("path") == path:
                    return dict(r)
        return {}

    def edit(self, text: str) -> None:
        xb = dict(self.state.xb)
        if not xb.get("open"):
            return
        texts = list(xb["texts"])
        texts[xb["comp"]] = str(text)
        self.state.xb = {**xb, "text": str(text), "texts": texts}
        self._schedule(DEBOUNCE)

    def component(self, i: int) -> None:
        xb = dict(self.state.xb)
        if xb.get("open") and 0 <= int(i) < len(xb["texts"]):
            self.state.xb = {**xb, "comp": int(i), "text": xb["texts"][int(i)]}
            self._seed(xb["texts"][int(i)])
            self._schedule(0)

    def axis(self, which: int, name: str) -> None:
        """A variable chosen for the horizontal (0) or vertical (1) axis; the one it replaces becomes a slider."""
        xb = dict(self.state.xb)
        axes = list(xb.get("axes") or [])
        if not xb.get("open") or name not in xb.get("used", []) or int(which) >= len(axes):
            return
        other = 1 - int(which)
        if len(axes) == 2 and axes[other] == name:
            axes[other] = axes[int(which)]
        axes[int(which)] = name
        self.state.xb = {**xb, "axes": axes}
        self._schedule(0)

    def set_range(self, name: str, which: int, value: Any) -> None:
        try:
            v = float(value)
        except (TypeError, ValueError):
            return
        lo, hi = self._ranges.get(name, [0.0, 1.0])
        lo, hi = (v, hi) if int(which) == 0 else (lo, v)
        if not lo < hi:
            return
        self._ranges = {**self._ranges, name: [lo, hi]}
        xb = dict(self.state.xb)
        sliders = {k: min(max(s, self._ranges[k][0]), self._ranges[k][1]) for k, s in (xb["sliders"] or {}).items()}
        self.state.xb = {**xb, "ranges": self._ranges, "sliders": sliders}
        self._schedule(0)

    def slider(self, name: str, value: Any) -> None:
        xb = dict(self.state.xb)
        if not xb.get("open") or name not in (xb.get("sliders") or {}):
            return
        self.state.xb = {**xb, "sliders": {**xb["sliders"], name: float(value)}}
        self._schedule(DEBOUNCE / 2)

    def apply(self) -> None:
        """The text written back to the field: a vector's every component, a number in SI like an expression."""
        xb = dict(self.state.xb)
        if not xb.get("open"):
            return
        self.close()
        if xb["labels"]:
            self.app.inspector.vector(xb["path"], xb["texts"], xb["unit"])
        else:
            self.app.set_key(xb["path"], xb["texts"][0], xb["unit"] or None)

    def close(self) -> None:
        self._cancel()
        self.state.xb = dict(CLOSED)

    # Ranges

    def _default_ranges(self, variables: list[str]) -> dict[str, list[float]]:
        box = self._mesh_box()
        t_stop = self._t_stop()
        out = {}
        flat = self.session.case_dim == 2
        for v in variables:
            if v == "z" and flat:
                out[v] = [0.0, 0.0]  # Mallard's z is 0 in 2D
            elif v in xp.SPATIAL and box is not None:
                i = xp.SPATIAL.index(v)
                lo, hi = box[2 * i], box[2 * i + 1]
                out[v] = [lo, hi] if hi > lo else [lo - 0.5, lo + 0.5]
            elif v == "t":
                out[v] = [0.0, t_stop if t_stop and t_stop > 0 else 1.0]
            else:
                out[v] = [0.0, 1.0]
        return out

    def _mesh_box(self) -> tuple[float, ...] | None:
        """The mesh's bounding box in the case view: its zones' and domain's, not the regions' or probes'."""
        boxes = [b.actor.GetBounds() for b in self.app.scene.blocks.values() if b.kind in ("mesh", "zone")]
        boxes = [b for b in boxes if b[0] <= b[1]]
        if not boxes:
            return None
        return tuple(min(b[i] for b in boxes) if i % 2 == 0 else max(b[i] for b in boxes) for i in range(6))

    def _t_stop(self) -> float | None:
        report = self.session.report
        cost = (report.data.get("cost") or {}) if report is not None else {}
        value = cost.get("t_stop")
        if value is None and self.session.doc.has("run.t_stop"):
            value = self.session.doc.get("run.t_stop")
        return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None

    # The preview

    def _cancel(self) -> None:
        if self._task and not self._task.done():
            self._task.cancel()
        self.session.mallard.supersede(GROUP)

    def _schedule(self, delay: float) -> None:
        self._cancel()
        self._task = asyncio.ensure_future(self._preview(delay))

    async def _preview(self, delay: float) -> None:
        await asyncio.sleep(delay)
        xb = dict(self.state.xb)
        if not xb.get("open"):
            return
        text = xb["text"].strip()
        if not text:
            with self.state:
                self.state.xb = {**xb, "error": "", "kind": "", "svg": "", "value": "", "used": []}
            return
        with self.state:
            self.state.xb = {**xb, "busy": True}
        Mallard.group(GROUP)
        try:
            result = await asyncio.to_thread(self._evaluate, xb, text)
        except Superseded:
            return
        except (MallardError, OSError) as e:
            result = {"error": f"mallard expression eval could not run: {e}"}
        with self.state:
            now = dict(self.state.xb)
            if now.get("open") and now.get("text", "").strip() == text:
                self.state.xb = {**now, **result, "busy": False}

    def _evaluate(self, xb: dict[str, Any], text: str) -> dict[str, Any]:
        """Mallard's values: first on a small grid to find the variables used, then on the preview's grid. An
        error leaves the last plot in place."""
        mallard, path = self.session.mallard, xb["path"]
        variables = xb["variables"]
        probe = mallard.eval_expression(path, text, xp.probe_grid(variables, self._ranges))
        if probe.get("error"):
            return {"error": str(probe["error"].get("message") or probe["error"])}
        used = xp.used_variables(probe)
        preview = xp.plan(used, xb.get("axes") or [], xb.get("sliders") or {}, self._ranges)
        if preview.kind == "number":
            values = probe.get("values") or [None]
            self._plot = None
            return {"error": "", "used": used, "kind": "number", "axes": [], "sliders": {}, "svg": "",
                    "value": xp.number_text(values[0])}  # fmt: skip
        reply = mallard.eval_expression(path, text, xp.plot_grid(preview, self._ranges))
        if reply.get("error"):
            return {"error": str(reply["error"].get("message") or reply["error"])}
        # Mallard gives a key's dimension but not its variables' units: those axes say "nd" only in a
        # nondimensional case and carry no unit otherwise.
        nd = self.session.nondimensional
        units = dict.fromkeys(xb["variables"], "nd") if nd else {}
        label = axis_label(xb["leaf"], "nd" if nd else xb["unit"])
        self._plot = xp.plot_of(reply, preview, units, label, self._title(xb, preview))
        return {
            "error": "",
            "used": used,
            "kind": preview.kind,
            "axes": preview.axes,
            "sliders": preview.fixed,
            "value": "",
            "svg": xp.svg(self._plot, self._palette()),
        }

    @staticmethod
    def _title(xb: dict[str, Any], preview: xp.Preview) -> str:
        comp = f"[{xb['comp']}]" if xb["labels"] else ""
        fixed = ", ".join(f"{k} = {fmt(v)}" for k, v in preview.fixed.items())
        return f"{xb['path']}{comp}" + (f" at {fixed}" if fixed else "")

    def _palette(self) -> dict[str, str]:
        return next(P for P in THEMES if P["name"] == self.state.theme)

    def _theme_changed(self, theme: str = "", **_: Any) -> None:
        xb = self.state.xb
        if xb.get("open") and self._plot is not None:
            self.state.xb = {**xb, "svg": xp.svg(self._plot, self._palette())}

    # Export

    def _export_dir(self) -> Path:
        return Path(self.session.project.root) / "exports"

    def _line_spec(self) -> PlotSpec | None:
        p = self._plot
        if p is None or len(p.axes) != 1:
            return None
        curve = Curve(p.value_label, list(p.coords[0]), [float(v) for v in p.values])
        return PlotSpec([curve], p.xlabel, p.ylabel, p.title)

    def _map_name(self) -> tuple[Path, str]:
        return self._export_dir(), f"{self.app.images._case()}-{self.state.xb.get('leaf') or 'expression'}"

    def _write_map(self, req: ImageRequest) -> list[Path]:
        plot = self._plot
        if plot is None or len(plot.axes) != 2:
            raise ValueError("the preview has no color map yet")
        palettes = [P for P in THEMES if P["name"] in req.themes]

        def draw(P: dict[str, str], fig: Any) -> None:
            xp.draw(plot, P, fig)

        if len(palettes) == 1:
            return [save_figure(req.path, palettes[0], draw, req.pixels, req.scale)]
        return [
            save_figure(req.path.with_name(f"{req.path.stem}-{P['name']}{req.path.suffix}"), P, draw, req.pixels,
                        req.scale)
            for P in palettes
        ]  # fmt: skip

    # Layout

    def badge(
        self,
        shown: str = "!r.readonly && r.expression.variables && r.widget !== 'vector'",
        field: str = "r.path",
        comp: str = "0",
    ) -> None:
        """f(x) in a field that takes an expression (a vector: in each component's box, opening the builder on that
        component): hovering says of which variables; a click opens the builder."""
        html.Button(
            "f(x)",
            v_if=shown,
            classes="fxb",
            title=("'Takes ' + r.expression.of + '. Click to build it with a live preview.'",),
            aria_label=(f"'Build the expression of ' + {field}",),
            click=(self.open, f"[r.path, {comp}]"),
        )

    def layout(self) -> None:
        insert = (  # a statement, not an arrow function, which Vue would take for the handler itself
            "const t = $event.target.closest('.xb-modal').querySelector('textarea');"
            " t.setRangeText({0}, t.selectionStart, t.selectionEnd, 'end'); t.focus();"
            " xb_edit = t.value; trigger('xb_text', [t.value])"
        )
        match = "(f.name + ' ' + f.description).toLowerCase().includes(xb_q.trim().toLowerCase())"
        with html.Div(classes="modal-scrim xb", v_if="xb.open"):
            with html.Div(
                classes="modal xb-modal",
                role="dialog",
                aria_label=("'Expression of ' + xb.path",),
                keydown_esc=self.close,
            ):
                with html.Div(classes="modal-head"):
                    html.Span("Expression")
                    html.Span("{{ xb.path }}", classes="mono muted xb-path")
                    html.Div(classes="grow")
                    html.Span(
                        "of {{ xb.variables.join(', ') || 'constants only' }}{{ xb.unit ? ', in ' + xb.unit : '' }}",
                        classes="muted xb-of",
                    )
                with html.Div(classes="modal-body xb-body"):
                    with html.Div(classes="xb-left"):
                        with html.Div(
                            v_if="xb.labels.length",
                            classes="segmented xb-comps",
                            role="tablist",
                            aria_label="component",
                        ):
                            html.Button(
                                "{{ lab }}",
                                v_for="(lab, i) in xb.labels",
                                key="lab",
                                role="tab",
                                classes=("xb.comp === i ? 'seg on' : 'seg'",),
                                __properties=[("aria_selected", "aria-selected")],
                                aria_selected=("String(xb.comp === i)",),
                                click="trigger('xb_comp', [i])",
                            )
                        html.Textarea(
                            value=("xb_edit",),
                            __properties=["value"],
                            classes="mono xb-text",
                            rows=4,
                            spellcheck="false",
                            aria_label=("'Expression of ' + xb.path",),
                            input="xb_edit = $event.target.value; trigger('xb_text', [xb_edit])",
                        )
                        html.Div("{{ xb.error }}", v_if="xb.error", classes="perr xb-error", role="alert")
                        html.Div("Variables", classes="xb-h")
                        with html.Div(classes="xb-chips"):
                            html.Button(
                                "{{ v }}",
                                v_for="v in xb.variables",
                                key="v",
                                classes=("['chip', 'mono', {used: xb.used.includes(v)}]",),
                                title=("'Insert ' + v",),
                                click=insert.format("v"),
                            )
                            html.Span("none: constants only", v_if="!xb.variables.length", classes="muted")
                        with html.Div(classes="xb-h xb-fhead"):
                            html.Span("Functions and constants")
                            html.Input(
                                classes="xb-q",
                                value=("xb_q",),
                                placeholder="Filter",
                                aria_label="Filter functions",
                                spellcheck="false",
                                input="xb_q = $event.target.value",
                            )
                        with html.Div(classes="xb-list", role="list"):
                            with html.Button(
                                v_for=f"f in xb_lang.functions.filter(f => {match})",
                                key="f.name",
                                classes="xb-item",
                                role="listitem",
                                title=("'Insert ' + f.name + '('",),
                                click=insert.format("f.name + '('"),
                            ):
                                html.Span("{{ f.signature }}", classes="mono xb-name")
                                html.Span("{{ f.description }}", classes="xb-desc")
                            with html.Button(
                                v_for=f"f in xb_lang.constants.filter(f => {match})",
                                key="f.name",
                                classes="xb-item",
                                role="listitem",
                                title=("'Insert ' + f.name",),
                                click=insert.format("f.name"),
                            ):
                                html.Span("{{ f.name }}", classes="mono xb-name")
                                html.Span("{{ f.description }}", classes="xb-desc")
                    with html.Div(classes="xb-right"):
                        with html.Div(classes="xb-phead"):
                            html.Span("{{ xb_kinds[xb.kind] || 'Preview' }}", classes="xb-kind")
                            html.Span("evaluating…", v_if="xb.busy", classes="muted xb-busy")
                            html.Div(classes="grow")
                            with html.Div(v_if="xb.kind === 'line'"):
                                self.app.images.button("expression-line", ".xb-plot", icon=True)
                            with html.Div(v_if="xb.kind === 'map'"):
                                self.app.images.button("expression-map", ".xb-plot", icon=True)
                        with html.Div(v_if="xb.kind === 'number'", classes="xb-number"):
                            html.Span("{{ xb.value }}", classes="mono xb-value")
                            html.Span("{{ xb.unit }}", v_if="xb.unit", classes="muted mono")
                        html.Div(v_if="xb.kind !== 'number' && xb.svg", v_html="xb.svg", classes="xb-plot")
                        html.Div(
                            "Type an expression to see it here.",
                            v_if="!xb.kind && !xb.svg",
                            classes="muted xb-empty",
                        )
                        with html.Div(v_if="xb.kind === 'map' && xb.used.length > 2", classes="xb-axes"):
                            for i, name in enumerate(("horizontal", "vertical")):
                                html.Span(name, classes="xb-label")
                                dropdown(
                                    f"xb.axes[{i}]",
                                    "xb.used",
                                    (self.axis, f"[{i}, $event.detail]"),
                                    f"{name} axis",
                                    classes="xb-axis",
                                )
                        with html.Div(
                            v_for="(value, name) in xb.sliders",
                            key="name",
                            classes="xb-slider",
                        ):
                            html.Span("{{ name }}", classes="mono xb-label")
                            html.Input(
                                type="range",
                                min=("xb.ranges[name][0]",),
                                max=("xb.ranges[name][1]",),
                                step=(f"(xb.ranges[name][1] - xb.ranges[name][0]) / {xp.SLIDER_STEPS}",),
                                value=("value",),
                                aria_label=("name + ' slider'",),
                                input="trigger('xb_slider', [name, Number($event.target.value)])",
                            )
                            html.Span("{{ Number(value.toPrecision(4)) }}", classes="mono xb-sval")
                        with html.Div(v_if="xb.used.length", classes="xb-ranges"):
                            html.Div("Ranges", classes="xb-h")
                            with html.Div(v_for="name in xb.used", key="name", classes="xb-range"):
                                html.Span("{{ name }}", classes="mono xb-label")
                                for i, end in enumerate(("from", "to")):
                                    html.Input(
                                        value=(f"xb.ranges[name][{i}]",),
                                        classes="mono",
                                        aria_label=(f"name + ' {end}'",),
                                        spellcheck="false",
                                        change=(self.set_range, f"[name, {i}, $event.target.value]"),
                                        keydown_enter="$event.target.blur()",
                                    )
                with html.Div(classes="actions doc-dialog-actions"):
                    html.Span(
                        "Evaluated by mallard expression eval, as the solver computes it",
                        classes="muted grow xb-note",
                    )
                    html.Button("Cancel", classes="btn", click=self.close)
                    html.Button("Apply", classes="btn primary", click=self.apply)


KINDS = {
    "number": "A constant",
    "line": "A line over its variable",
    "map": "A color map",
}


def _function(f: dict[str, Any]) -> dict[str, str]:
    """A function as the list shows it: its arguments as its description names them (`atan2(y, x): ...`), else
    x, y, z in order, with `…` where it takes any number."""
    name, description = str(f["name"]), str(f.get("description", ""))
    lo, hi = int(f.get("min_args") or 0), f.get("max_args")
    own = SIGNATURE.match(description)
    if own and own[1] == name:
        args = own[2].strip()
    else:
        n = max(lo, 2) if hi is None else lo
        args = ", ".join(ARGS[i] if i < len(ARGS) else f"x{i + 1}" for i in range(n)) + (", …" if hi is None else "")
    return {"name": name, "signature": f"{name}({args})", "description": description}


def _constant(c: dict[str, Any]) -> dict[str, str]:
    return {"name": str(c["name"]), "description": str(c.get("description", ""))}

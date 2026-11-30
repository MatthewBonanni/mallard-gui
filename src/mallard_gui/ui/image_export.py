"""Image export, one dialog for every figure and view: SVG or PNG, the PNG at 1x, 2x or 4x of the size shown or
at a width x height with the aspect ratio locked, saved where the OS save dialog says.

A page registers a target (`register`, or `register_plot` for a `PlotSpec`) and lays out its button (`button`):
the button measures the figure on the page, the dialog chooses, and the target's `write` gets an `ImageRequest`.
The last choice of each kind of view is kept in the settings.
"""

from __future__ import annotations

import asyncio
import contextlib
import inspect
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from trame.widgets import html

from ..export import PlotSpec, plot_image, safe_name
from ..health import CRITICAL, INFO
from ..settings import IMAGE_SIDE

if TYPE_CHECKING:
    from .app import App

SCALES = (1, 2, 4)
NO_SVG = "SVG is for 2D plots: a 3D view is rendered surfaces, which an SVG could only wrap as a raster image"


@dataclass(frozen=True)
class ImageRequest:
    path: Path
    format: str  # "png" or "svg"
    pixels: tuple[int, int]  # a PNG's exact size; an SVG's canvas, in px
    scale: float  # the pixels per px of the page
    themes: tuple[str, ...]  # "light" and/or "dark"
    extra: Any = None  # what the button sent beside the size (a view's camera)


Writer = Callable[[ImageRequest], "list[Path] | Awaitable[list[Path] | None] | None"]


@dataclass(frozen=True)
class Target:
    kind: str  # the last choice is remembered per kind: "plot", "case-view", "results-view"
    title: str  # "the case view": the dialog's title and the save dialog's
    vector: bool  # SVG offered: a 2D plot
    name: Callable[[], tuple[Path, str]]  # where the save dialog starts, and the file's stem
    write: Writer


def scale_for(ratio: float) -> int:
    """The preset nearest the screen's pixel ratio: by default a PNG is the pixels the figure is drawn with."""
    return min(SCALES, key=lambda s: (abs(s - ratio), -s))


def clamp(v: float) -> int:
    return max(16, min(IMAGE_SIDE, round(v)))


def locked(base: tuple[float, float], width: float | None = None, height: float | None = None) -> tuple[int, int]:
    """A width or a height, and the other from `base`'s aspect ratio."""
    bw, bh = base
    if width is not None:
        w = clamp(width)
        return w, clamp(w * bh / bw)
    h = clamp(height or bh)
    return clamp(h * bw / bh), h


class ImageExport:
    def __init__(self, app: App) -> None:
        self.app = app
        self.state = app.state
        self.targets: dict[str, Target] = {}
        self._extra: Any = None
        self.state.ix = {"open": False}
        server = app.server
        server.trigger("image_open")(self.open)
        server.trigger("image_set")(self.set)
        server.trigger("image_save")(self.save)

    def register(self, key: str, target: Target) -> None:
        self.targets[key] = target

    def register_plot(
        self, key: str, spec: Callable[[], PlotSpec | None], directory: Callable[[], Path], title: str = "the plot"
    ) -> None:
        """A plot drawn from its `PlotSpec`, in the docs' figure style, in the theme shown or in both."""

        def name() -> tuple[Path, str]:
            s = spec()
            label = (s.title or s.ylabel) if s is not None else ""
            return directory(), f"{self._case()}-{safe_name(label or key)}"

        def write(req: ImageRequest) -> list[Path] | None:
            s = spec()
            if s is None or not s.curves:
                raise ValueError("the plot has no data yet")
            return plot_image(s, req.path, req.pixels, req.scale, req.themes)

        self.register(key, Target("plot", title, True, name, write))

    def _case(self) -> str:
        return safe_name(self.app.session.project.root.name)

    # The dialog

    def open(self, key: str, size: Any = None, extra: Any = None) -> None:
        """The button's figure measured on the page (`size`: width, height in px, the screen's pixel ratio)."""
        target = self.targets.get(key)
        if target is None:
            return
        size = size if isinstance(size, dict) else {}
        base = (max(float(size.get("width") or 640), 1.0), max(float(size.get("height") or 360), 1.0))
        ratio = float(size.get("ratio") or 1)
        kept = self.app.settings_page.settings.image_choice(target.kind)
        fmt = kept.get("format", "svg" if target.vector else "png")
        scale = int(kept.get("scale", scale_for(ratio)))
        width, height = locked(base, width=kept["width"]) if "width" in kept else locked(base, width=base[0] * ratio)
        self._extra = extra
        self.state.ix = self._sized(
            {
                "open": True,
                "key": key,
                "title": target.title,
                "vector": target.vector,
                "plot": target.kind == "plot",
                "format": fmt if target.vector else "png",
                "scale": scale,
                "width": width,
                "height": height,
                "base": list(base),
                "lock": True,
                "pair": bool(kept.get("pair", False)),
                "theme": self.state.theme,
            }
        )

    @staticmethod
    def _sized(ix: dict[str, Any]) -> dict[str, Any]:
        """`out`: the PNG's pixels, from the preset or the width and height."""
        bw, bh = ix["base"]
        s = ix["scale"]
        ix["out"] = [clamp(bw * s), clamp(bh * s)] if s else [ix["width"], ix["height"]]
        return ix

    def set(self, field: str, value: Any) -> None:
        ix = dict(self.state.ix)
        if not ix.get("open"):
            return
        base = (float(ix["base"][0]), float(ix["base"][1]))
        if field == "format" and value in ("png", "svg") and (value == "png" or ix["vector"]):
            ix["format"] = value
        elif field == "scale" and value in (0, *SCALES):
            if value == 0 and ix["scale"]:
                ix["width"], ix["height"] = ix["out"]  # custom starts from the preset shown
            ix["scale"] = value
        elif field in ("width", "height"):
            try:
                v = float(value)
            except (TypeError, ValueError):
                v = float(ix[field])
            if ix["lock"]:
                ix["width"], ix["height"] = locked(base, v) if field == "width" else locked(base, height=v)
            else:
                ix[field] = clamp(v)
            ix["scale"] = 0
        elif field == "lock":
            ix["lock"] = bool(value)
            if ix["lock"]:
                ix["width"], ix["height"] = locked(base, width=ix["width"])
        elif field == "pair":
            ix["pair"] = bool(value)
        self.state.ix = self._sized(ix)

    def cancel(self) -> None:
        self.state.ix = {"open": False}
        self._extra = None

    def save(self) -> None:
        ix = dict(self.state.ix)
        target = self.targets.get(str(ix.get("key")))
        if not ix.get("open") or target is None:
            return
        fmt, extra = ix["format"], self._extra
        self.cancel()
        with contextlib.suppress(OSError):  # a read-only settings file forgets the choice, not the export
            self.app.settings_page.settings.set_image_choice(
                target.kind,
                {"format": fmt, "scale": ix["scale"], "width": ix["width"], "height": ix["height"], "pair": ix["pair"]},
            )
        if fmt == "svg":
            pixels, scale = (round(ix["base"][0]), round(ix["base"][1])), 1.0
        else:
            pixels = (int(ix["out"][0]), int(ix["out"][1]))
            scale = pixels[0] / ix["base"][0]
        themes = ("light", "dark") if ix["plot"] and ix["pair"] else (str(self.state.theme),)
        directory, stem = target.name()

        def chosen(path: Path) -> None:
            path = path if path.suffix.lower() == f".{fmt}" else path.with_name(f"{path.name}.{fmt}")
            req = ImageRequest(path, fmt, pixels, scale, themes, extra)
            self._schedule(self._write(target, req))

        self.app.paths.choose(
            f"image_{fmt}", directory, f"{stem}.{fmt}", chosen, title=f"Export {target.title} as {fmt.upper()}"
        )

    def _schedule(self, coro: Awaitable[None]) -> None:
        task = asyncio.ensure_future(coro)
        self.app._tasks.add(task)
        task.add_done_callback(self.app._tasks.discard)

    async def _write(self, target: Target, req: ImageRequest) -> None:
        try:
            got = target.write(req)
            paths = await got if inspect.isawaitable(got) else got
        except (OSError, ValueError, RuntimeError) as e:
            with self.state:
                self.app.health.toast("Export failed", str(e), CRITICAL)
            return
        if not paths:
            return
        root = self.app.session.project.root
        shown = ", ".join(str(p.relative_to(root) if p.is_relative_to(root) else p) for p in paths)
        size = "" if req.format == "svg" else f" · {req.pixels[0]}×{req.pixels[1]} px"
        with self.state:
            self.app.health.toast(f"Exported {req.format.upper()}{size}", shown, INFO, path=str(paths[0]))

    # Layout

    def button(self, key: str, figure: str, *, extra: str = "null", disabled: str = "", icon: bool = False) -> None:
        """The button that opens the dialog for `key`, measuring `figure` (a CSS selector) as shown; `extra` is a
        page expression sent with it."""
        click = (self.open, f"['{key}', window.mallardImage.size('{figure}'), {extra}]")
        title = "Export as an image: SVG or PNG at a chosen resolution"
        if icon:
            html.Button(
                v_html="icons.camera",
                classes="icon-btn",
                click=click,
                title=title,
                aria_label="Export as an image",
                disabled=(disabled,) if disabled else False,
            )
        else:
            html.Button("Image", classes="tb", click=click, title=title, disabled=(disabled,) if disabled else False)

    def layout(self) -> None:
        with html.Div(classes="modal-scrim image-export", v_if="ix.open", keydown_esc=self.cancel):
            with html.Div(classes="modal", role="dialog", aria_label=("'Export ' + ix.title",)):
                with html.Div(classes="modal-head"):
                    html.Span("Export {{ ix.title }}")
                with html.Div(classes="modal-body"):
                    with html.Div(classes="prow"):
                        html.Div("format", classes="plabel")
                        with html.Div(classes="pval"):
                            with html.Div(classes="segmented", role="radiogroup", aria_label="format"):
                                html.Button(
                                    "PNG",
                                    classes=("ix.format === 'png' ? 'seg on' : 'seg'",),
                                    role="radio",
                                    __properties=[("aria_checked", "aria-checked")],
                                    aria_checked=("String(ix.format === 'png')",),
                                    click="trigger('image_set', ['format', 'png'])",
                                )
                                with html.Span(title=(f"ix.vector ? 'Vector output, with real text' : '{NO_SVG}'",)):
                                    html.Button(
                                        "SVG",
                                        classes=("ix.format === 'svg' ? 'seg on' : 'seg'",),
                                        role="radio",
                                        __properties=[("aria_checked", "aria-checked")],
                                        aria_checked=("String(ix.format === 'svg')",),
                                        disabled=("!ix.vector",),
                                        click="trigger('image_set', ['format', 'svg'])",
                                    )
                    with html.Div(classes="prow", v_if="ix.format === 'png'"):
                        html.Div("resolution", classes="plabel")
                        with html.Div(classes="pval"):
                            with html.Div(classes="segmented", role="radiogroup", aria_label="resolution"):
                                for s in SCALES:
                                    html.Button(
                                        f"{s}x",
                                        classes=(f"ix.scale === {s} ? 'seg on' : 'seg'",),
                                        role="radio",
                                        __properties=[("aria_checked", "aria-checked")],
                                        aria_checked=(f"String(ix.scale === {s})",),
                                        title=f"{s} times the size shown",
                                        click=f"trigger('image_set', ['scale', {s}])",
                                    )
                                html.Button(
                                    "Custom",
                                    classes=("ix.scale === 0 ? 'seg on' : 'seg'",),
                                    role="radio",
                                    __properties=[("aria_checked", "aria-checked")],
                                    aria_checked=("String(ix.scale === 0)",),
                                    click="trigger('image_set', ['scale', 0])",
                                )
                    with html.Div(classes="prow ix-size", v_if="ix.format === 'png' && ix.scale === 0"):
                        html.Div("size", classes="plabel")
                        with html.Div(classes="pval"):
                            html.Input(
                                type="number",
                                min=16,
                                max=IMAGE_SIDE,
                                value=("ix.width",),
                                aria_label="width",
                                classes="mono",
                                change="trigger('image_set', ['width', $event.target.value])",
                            )
                            html.Span("×", classes="muted")
                            html.Input(
                                type="number",
                                min=16,
                                max=IMAGE_SIDE,
                                value=("ix.height",),
                                aria_label="height",
                                classes="mono",
                                change="trigger('image_set', ['height', $event.target.value])",
                            )
                            html.Span("px", classes="muted")
                            with html.Label(classes="set-check", title="Keep the figure's aspect ratio"):
                                html.Input(
                                    type="checkbox",
                                    checked=("ix.lock",),
                                    change="trigger('image_set', ['lock', $event.target.checked])",
                                )
                                html.Span("lock aspect ratio")
                    with html.Div(classes="prow", v_if="ix.plot", title=("'Unchecked: the theme shown, ' + ix.theme",)):
                        html.Div("theme", classes="plabel")
                        with html.Div(classes="pval"):
                            with html.Label(classes="set-check", title="Mallard's documentation figures come in pairs"):
                                html.Input(
                                    type="checkbox",
                                    checked=("ix.pair",),
                                    change="trigger('image_set', ['pair', $event.target.checked])",
                                )
                                html.Span("light and dark pair: -light and -dark files")
                    with html.Div(classes="prow"):
                        html.Div("output", classes="plabel")
                        html.Div(
                            "{{ ix.format === 'svg' ? 'vector, ' + Math.round(ix.base[0]) + ' × ' + "
                            "Math.round(ix.base[1]) + ' px' : ix.out[0] + ' × ' + ix.out[1] + ' px' }}",
                            classes="pval ro mono ix-out",
                        )
                with html.Div(classes="actions doc-dialog-actions"):
                    html.Div(classes="grow")
                    html.Button("Cancel", classes="btn", click=self.cancel)
                    html.Button("Save…", classes="btn primary", click="trigger('image_save')")

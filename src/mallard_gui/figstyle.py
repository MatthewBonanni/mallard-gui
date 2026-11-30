"""The style of Mallard's documentation figures (`tools/docs/figstyle.py` at MatthewBonanni/mallard@1fa6e0b05):
a figure drawn for the light or the dark theme, as SVG with a transparent background and real text, or as PNG.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import matplotlib

matplotlib.use("Agg")  # no GUI backend: drawing never makes this process an application
import matplotlib.pyplot as plt
from matplotlib.figure import Figure

Palette = dict[str, str]

LIGHT: Palette = {
    "name": "light",
    "bg": "#ffffff",
    "fg": "#1f1a1d",
    "muted": "#6b6166",
    "line": "#3b3338",
    "mesh": "#c9bfc4",
    "faint": "#ece6e9",
    "panel": "#f6f1f3",
    "teal": "#12655f",
    "flame": "#d9730d",
    "plum": "#7b3f6e",
    "blue": "#2f6db5",
    "red": "#c0392b",
    "green": "#3a7d2c",
    "gold": "#b58900",
}
DARK: Palette = {
    "name": "dark",
    "bg": "#171114",
    "fg": "#ece4e7",
    "muted": "#a99ea3",
    "line": "#cfc6ca",
    "mesh": "#4d4247",
    "faint": "#2a2126",
    "panel": "#211a1e",
    "teal": "#5fcfc1",
    "flame": "#f2a04d",
    "plum": "#d79bcb",
    "blue": "#7fb0ea",
    "red": "#f08070",
    "green": "#8fd17f",
    "gold": "#e3c45a",
}
THEMES = (LIGHT, DARK)
CYCLE = ("teal", "flame", "plum", "blue", "red", "green", "gold")


SANS = ("Helvetica", "Arial", "DejaVu Sans")
MONO = ("JetBrains Mono", "Menlo", "Consolas", "DejaVu Sans Mono")  # the GUI's mono font, then fallbacks


def _installed(families: tuple[str, ...]) -> str:
    from matplotlib import font_manager

    names = {f.name for f in font_manager.fontManager.ttflist}
    return next((f for f in families if f in names), families[-1])


def rc(P: Palette) -> dict[str, Any]:
    return {
        "font.family": list(SANS),
        # Mathtext for labels (`plots.mpl_label`): literals in the mono font, units' exponents as superscripts
        "mathtext.fontset": "custom",
        "mathtext.rm": _installed(SANS),
        "mathtext.tt": _installed(MONO),
        "mathtext.default": "regular",
        "font.size": 13,
        "svg.fonttype": "none",
        "svg.hashsalt": "mallard",
        "text.color": P["fg"],
        "axes.labelcolor": P["fg"],
        "axes.edgecolor": P["muted"],
        "axes.facecolor": "none",
        "axes.titlesize": 14,
        "axes.labelsize": 13,
        "axes.spines.top": False,
        "axes.spines.right": False,
        "xtick.color": P["muted"],
        "ytick.color": P["muted"],
        "xtick.labelcolor": P["fg"],
        "ytick.labelcolor": P["fg"],
        "xtick.labelsize": 12,
        "ytick.labelsize": 12,
        "legend.frameon": False,
        "legend.fontsize": 12,
        "figure.facecolor": "none",
        "savefig.facecolor": "none",
        "savefig.transparent": True,
        "lines.linewidth": 1.8,
        "hatch.color": P["muted"],
    }


def save_figure(
    path: Path, P: Palette, draw: Callable[[Palette, Figure], None], pixels: tuple[int, int], scale: float
) -> Path:
    """One figure drawn in `P`'s theme, as SVG (transparent, real text) or PNG (the theme's background, exactly
    `pixels`) by `path`'s suffix; the text is sized for 96 dpi times `scale`."""
    path.parent.mkdir(parents=True, exist_ok=True)
    dpi = 96 * scale
    with plt.rc_context(rc(P)):  # type: ignore[arg-type]
        fig = plt.figure(figsize=(pixels[0] / dpi, pixels[1] / dpi), dpi=dpi, layout="constrained")
        try:
            draw(P, fig)
            if path.suffix.lower() == ".svg":
                fig.savefig(path, format="svg", metadata={"Date": None})
            else:
                fig.savefig(path, format="png", dpi=dpi, facecolor=P["bg"], transparent=False)
        finally:
            plt.close(fig)
    return path

"""The one dropdown for a finite set of values: a button showing the value (or, dimmed, what applies unset) that
opens the list with a search field focused (assets/dropdown.js). Every choice among values in the inspector uses
it, so they look and act alike."""

from __future__ import annotations

from typing import Any

from trame.widgets import html

# A unit split at its exponents, which then alternate with the text: "kg/m^3" -> ["kg/m", "3", ""]
UNIT_PARTS = r"/\^(-?[\d.]+)/"


def unit_text(expr: str, **attrs: Any) -> None:
    """The unit `expr` typeset as the plots set it, its exponents raised (kg/m³)."""
    with html.Span(**attrs):
        html.Span(
            "{{ p }}",
            v_for=f"(p, i) in String({expr}).split({UNIT_PARTS})",
            key="i",
            classes=("{'m-sup': i % 2}",),
        )


def dropdown(
    value: str,
    options: str,
    pick: Any,
    label: Any,
    placeholder: str = "''",
    free: str = "false",
    classes: str = "",
    swatch: str = "",
    units: bool = False,
    **attrs: Any,
) -> None:
    """A dropdown of the expression `options` (strings, or {value, label, note, swatch}) showing `value`, else
    `placeholder`; `pick` gets the chosen value as `$event.detail`. With `free`, text that names no option can
    be picked as typed. `swatch` is the expression of an SVG drawn before the value (a colormap's). With `units`,
    the value and the options are units, typeset with their exponents raised."""
    with html.Button(
        type="button",
        classes=f"dd {classes}".strip(),
        aria_haspopup="listbox",
        aria_label=label,
        title=attrs.pop("title", (f"{value} || ({placeholder})",)),
        data_options=(f"JSON.stringify({options} || [])",),
        data_value=(f"{value} ?? ''",),
        data_free=(f"({free}) ? '1' : null",),
        data_units=("'1'" if units else "null",),
        __properties=[
            ("aria_haspopup", "aria-haspopup"),
            ("data_options", "data-options"),
            ("data_value", "data-value"),
            ("data_free", "data-free"),
            ("data_units", "data-units"),
        ],
        __events=[("dd_pick", "dd-pick"), ("dd_active", "dd-active")],
        dd_pick=pick,
        **attrs,
    ):
        if swatch:
            html.Span(v_html=swatch, classes="dd-swatch")
        shown = f"{value} || ({placeholder})"
        if units:
            unit_text(shown, classes=(f"['dd-text', {{dim: !({value})}}]",))
        else:
            html.Span(f"{{{{ {shown} }}}}", classes=(f"['dd-text', {{dim: !({value})}}]",))
        html.Span(v_html="icons.down", classes="dd-caret", aria_hidden="true")

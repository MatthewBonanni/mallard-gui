"""Context menus and selectable lists: the bindings of `assets/menu.js`, so every list selects, opens its menu and
deletes alike. Arguments are client expressions."""

from __future__ import annotations

from typing import Any


def _merge(attrs: dict[str, Any], extra: dict[str, Any]) -> dict[str, Any]:
    out = {**attrs, **{k: v for k, v in extra.items() if not k.startswith("__")}}
    for k in ("__properties", "__events"):
        if k in extra or k in attrs:
            out[k] = [*attrs.get(k, []), *extra.get(k, [])]
    return out


def context_menu(items: str, pick: str, label: str | None = None, **attrs: Any) -> dict[str, Any]:
    """An element's context menu: `items` a list of menu items (menu.js), `pick` run with the picked id as
    `$event.detail`; `label` names the menu for screen readers."""
    extra: dict[str, Any] = {
        "data_menu": (f"JSON.stringify({items})",),
        "menu_pick": pick,
        "__properties": [("data_menu", "data-menu")],
        "__events": [("menu_pick", "menu-pick")],
    }
    if label:
        extra["data_menu_label"] = (label,)
        extra["__properties"].append(("data_menu_label", "data-menu-label"))
    return _merge(attrs, extra)


def selectable_list(sel: str, delete: str, **attrs: Any) -> dict[str, Any]:
    """A list's container: Delete or Backspace runs `delete` while the selection `sel` (a state array) has keys
    and no field has the focus; Escape clears it."""
    keydown = (
        f"window.mallardList.isDelete($event) ? ({sel}.length && ($event.preventDefault(), {delete})) : "
        f"($event.key === 'Escape' && {sel}.length && ({sel} = []))"
    )
    extra: dict[str, Any] = {
        "data_list": "",
        "keydown": keydown,
        "aria_multiselectable": "true",
        "__properties": [("data_list", "data-list"), ("aria_multiselectable", "aria-multiselectable")],
    }
    if "tabindex" not in attrs:
        extra["tabindex"] = "-1"
    return _merge(attrs, extra)


def selectable_item(
    sel: str, key: str, then: str = "", show: str = "", shown: str = "", **attrs: Any
) -> dict[str, Any]:
    """An item of a selectable list known by `key`: a click selects it (Cmd/Ctrl toggles, Shift extends) and
    runs `then`; a right click selects it unless it is already in the selection. A list that shows one item
    (`shown`, the Properties of a node) runs `show` when the item clicked stays selected, or a right click selects
    it alone."""
    after = [then] if then else []
    on_context = ""
    if show:
        after.append(f"{sel}.includes({key}) && {show}")
        on_context = f"; {sel}[0] === {key} && {key} !== {shown} && {show}"
    extra: dict[str, Any] = {
        "data_key": (key,),
        "click": "; ".join([f"{sel} = window.mallardList.click($event, {sel})", *after]),
        "contextmenu": f"{sel} = window.mallardList.context($event, {sel}){on_context}",
        "aria_selected": (f"String({sel}.includes({key}))",),
        "__properties": [("data_key", "data-key"), ("aria_selected", "aria-selected")],
    }
    return _merge(attrs, extra)


def delete_item(items: str, **opts: str) -> str:
    """The Delete item of a list's menu over `items` (an array of {label, noun}): its label counts them. `opts`
    are client expressions: `icon`, `noun` (for a mix), `reason` (why it is off when nothing can be deleted),
    `verb` (Remove)."""
    fields = ", ".join(f"{k}: {v}" for k, v in opts.items())
    return f"window.mallardList.deleteItem({items}, {{{fields}}})"

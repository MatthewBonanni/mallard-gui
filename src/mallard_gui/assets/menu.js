// Context menus and selectable lists, one implementation for the whole page (ui/menu.py writes the bindings).
//
// Menus. An element with `data-menu` (JSON: a list of items) opens it on a right click, Shift+F10 or the
// ContextMenu key while it has focus; the browser's own menu is suppressed there only. An item is
// {id, label, shortcut, icon (SVG markup), danger, disabled, reason} or {separator: true}; a disabled item stays
// in the menu with its reason. A pick is a `menu-pick` event on the element whose detail is the item's id. The
// element's own contextmenu handler runs first (a list selects the item there), and the menu is read after the
// page has drawn that (with `data-menu-pending`, once it is cleared). `mallardContext.open(el, items, x, y,
// pick)` opens one from script. Arrow keys, Home and End move, Enter or Space picks, Escape or Tab closes; the focus goes back to the element, or to its list when
// a pick removed it.
//
// Lists. A container with `data-list` holds items with `data-key`; `mallardList.click($event, sel)` is the
// selection after a click on one (Cmd-click toggles, Ctrl-click off the Mac, Shift-click extends from the
// anchor), `context($event, sel)` after a right click (an item outside the selection becomes it), and
// `isDelete($event)` says whether a key is Delete or Backspace outside any field. A selection is an array of
// keys in the order they were added; its last key is the anchor.
(() => {
  const mac = /Mac|iPhone|iPad/.test(navigator.platform || navigator.userAgent);
  const EDITABLE = "input, textarea, select, [contenteditable]:not([contenteditable='false']), .cm-editor";
  let cur = null; // {pop, owner, scope, pick, items}
  let opened = 0; // when a menu last opened, so the browser's own event after a key that opened it is ignored

  const editable = (el) => el instanceof Element && !!el.closest(EDITABLE);

  function parse(el) {
    try {
      const items = JSON.parse(el.dataset.menu || "[]");
      return Array.isArray(items) ? items.filter((i) => i && (i.separator || i.label)) : [];
    } catch (e) {
      return [];
    }
  }

  function close(refocus) {
    if (!cur) return;
    const { pop, owner, scope } = cur;
    cur = null;
    pop.remove();
    owner.removeAttribute("aria-expanded");
    if (refocus) (owner.isConnected ? owner : scope && scope.isConnected ? scope : null)?.focus({ preventScroll: true });
  }

  const entries = () => (cur ? [...cur.pop.querySelectorAll("[role=menuitem]")] : []);

  function focusItem(i) {
    const all = entries();
    if (!all.length) return;
    all[(i + all.length) % all.length].focus();
  }

  function choose(item) {
    if (!cur || item.getAttribute("aria-disabled") === "true") return;
    const { owner, scope, pick } = cur;
    const id = item.dataset.id;
    close(true);
    if (pick) pick(id);
    else owner.dispatchEvent(new CustomEvent("menu-pick", { detail: id, bubbles: false }));
    // A pick that removes its element (Delete) leaves the focus with the list, where Delete works again.
    setTimeout(() => {
      if (!owner.isConnected && scope && scope.isConnected && !scope.contains(document.activeElement)) scope.focus();
    }, 400);
  }

  function key(ev) {
    if (!cur) return;
    const all = entries();
    const at = all.indexOf(document.activeElement);
    if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
      ev.preventDefault();
      focusItem(at + (ev.key === "ArrowDown" ? 1 : -1));
    } else if (ev.key === "Home" || ev.key === "End") {
      ev.preventDefault();
      focusItem(ev.key === "Home" ? 0 : -1);
    } else if (ev.key === "Enter" || ev.key === " ") {
      ev.preventDefault();
      if (at >= 0) choose(all[at]);
    } else if (ev.key === "Escape") {
      ev.preventDefault();
      ev.stopPropagation();
      close(true);
    } else if (ev.key === "Tab") {
      ev.preventDefault();
      close(true);
    } else if (ev.key.length === 1 && !ev.metaKey && !ev.ctrlKey && !ev.altKey) {
      const k = ev.key.toLowerCase(); // the next item starting with the letter
      const order = [...all.slice(at + 1), ...all.slice(0, at + 1)];
      const next = order.find((e) => e.dataset.label.toLowerCase().startsWith(k));
      if (next) next.focus();
    }
  }

  function open(owner, items, x, y, pick) {
    close(false);
    if (!items.length) return;
    const pop = document.createElement("div");
    pop.className = "ctx-menu";
    pop.setAttribute("role", "menu");
    pop.setAttribute("aria-label", owner.dataset.menuLabel || owner.getAttribute("aria-label") || "Actions");
    let n = 0;
    for (const it of items) {
      if (it.separator) {
        if (pop.lastChild && pop.lastChild.getAttribute("role") !== "separator") {
          const sep = document.createElement("div");
          sep.className = "ctx-sep";
          sep.setAttribute("role", "separator");
          pop.append(sep);
        }
        continue;
      }
      const el = document.createElement("div");
      el.className = "ctx-item" + (it.danger ? " danger" : "");
      el.setAttribute("role", "menuitem");
      el.tabIndex = -1;
      el.dataset.id = String(it.id ?? "");
      el.dataset.label = String(it.label);
      const icon = document.createElement("span");
      icon.className = "ctx-icon";
      icon.setAttribute("aria-hidden", "true");
      if (it.icon) icon.innerHTML = it.icon;
      const label = document.createElement("span");
      label.className = "ctx-label";
      label.textContent = it.label;
      el.append(icon, label);
      if (it.shortcut) {
        const sc = document.createElement("span");
        sc.className = "ctx-key";
        sc.textContent = it.shortcut;
        el.append(sc);
        el.setAttribute("aria-keyshortcuts", it.shortcut);
      }
      if (it.disabled) {
        el.setAttribute("aria-disabled", "true");
        if (it.reason) {
          const why = document.createElement("span");
          why.className = "ctx-why";
          why.id = `ctx-why-${++n}`;
          why.textContent = it.reason;
          el.title = it.reason;
          el.setAttribute("aria-describedby", why.id);
          label.append(why);
        }
      }
      pop.append(el);
    }
    if (pop.lastChild && pop.lastChild.getAttribute("role") === "separator") pop.lastChild.remove();
    document.body.append(pop);
    const w = pop.offsetWidth, h = pop.offsetHeight;
    pop.style.left = `${Math.max(4, Math.min(x, window.innerWidth - w - 4))}px`;
    pop.style.top = `${Math.max(4, y + h > window.innerHeight - 4 ? y - h : y)}px`;
    cur = { pop, owner, scope: owner.closest("[data-list]"), pick, items };
    owner.setAttribute("aria-expanded", "true");
    opened = Date.now();
    pop.addEventListener("keydown", key);
    pop.addEventListener("mousedown", (ev) => ev.preventDefault());
    pop.addEventListener("click", (ev) => {
      const item = ev.target.closest("[role=menuitem]");
      if (item) choose(item);
    });
    pop.addEventListener("mousemove", (ev) => {
      const item = ev.target.closest("[role=menuitem]");
      if (item && item !== document.activeElement) item.focus({ preventScroll: true });
    });
    const first = entries().find((e) => e.getAttribute("aria-disabled") !== "true");
    (first || entries()[0])?.focus();
  }

  // An element whose items wait for the server (`data-menu-pending`, a run's state after it is selected) opens
  // once they are in, or after 2 s as they are.
  function openWhenReady(owner, x, y, since = Date.now()) {
    if (owner.dataset.menuPending && owner.isConnected && Date.now() - since < 2000) {
      setTimeout(() => openWhenReady(owner, x, y, since), 50);
      return;
    }
    if (owner.isConnected) open(owner, parse(owner), x, y);
  }

  document.addEventListener("contextmenu", (ev) => {
    const owner = ev.target instanceof Element && ev.target.closest("[data-menu]");
    if (!owner || editable(ev.target)) return; // a right click closed any menu on its mousedown
    if (!owner.dataset.menuPending && !owner.hasAttribute("data-key") && !parse(owner).length) return; // none here
    ev.preventDefault();
    if (ev.detail === -1) return; // ours, sent for a key below: opened there
    if (cur && cur.owner === owner && Date.now() - opened < 300) return; // the browser's after a key we took
    const x = ev.clientX, y = ev.clientY;
    setTimeout(() => openWhenReady(owner, x, y), 0); // after the element's handler has been drawn
  });

  document.addEventListener("keydown", (ev) => {
    if (!(ev.key === "ContextMenu" || (ev.key === "F10" && ev.shiftKey))) return;
    const at = document.activeElement;
    const owner = at instanceof Element && !editable(at) && at.closest("[data-menu]");
    if (!owner) return;
    ev.preventDefault();
    const r = owner.getBoundingClientRect();
    const x = r.left + Math.min(24, r.width / 2), y = r.top + r.height;
    // The element's own handler sees a context menu event, as for a right click
    owner.dispatchEvent(new MouseEvent("contextmenu", { bubbles: true, cancelable: true, clientX: x, clientY: y, detail: -1 }));
    setTimeout(() => openWhenReady(owner, x, y), 0);
  });

  document.addEventListener("mousedown", (ev) => { if (cur && !cur.pop.contains(ev.target)) close(false); }, true);
  window.addEventListener("resize", () => close(false));
  window.addEventListener("blur", () => close(false));
  // A wheel outside closes it, as a native menu does: not a scroll the page makes (a clicked row into view)
  document.addEventListener("wheel", (ev) => { if (cur && !cur.pop.contains(ev.target)) close(false); }, { capture: true, passive: true });

  // Lists

  function keysOf(item) {
    const list = item.closest("[data-list]");
    if (!list) return [item.dataset.key];
    return [...list.querySelectorAll("[data-key]")].filter((e) => e.getClientRects().length).map((e) => e.dataset.key);
  }

  // The selection after a click on `key` of `keys` (in their order on the page), with the event's modifiers.
  function select(sel, key, keys, e) {
    sel = Array.isArray(sel) ? sel.filter((k) => keys.includes(k)) : [];
    if (e && (mac ? e.metaKey : e.ctrlKey)) return sel.includes(key) ? sel.filter((k) => k !== key) : [...sel, key];
    if (e && e.shiftKey && sel.length) {
      const anchor = sel[sel.length - 1];
      const a = keys.indexOf(anchor), b = keys.indexOf(key);
      const range = keys.slice(Math.min(a, b), Math.max(a, b) + 1);
      return [...(a <= b ? range.reverse() : range).filter((k) => k !== anchor), anchor];
    }
    return [key];
  }

  function click(e, sel) {
    const item = e.currentTarget;
    return select(sel, item.dataset.key, keysOf(item), e);
  }

  function context(e, sel) {
    const key = e.currentTarget.dataset.key;
    return Array.isArray(sel) && sel.includes(key) ? sel : [key];
  }

  const isDelete = (e) => (e.key === "Delete" || e.key === "Backspace") && !e.altKey && !e.ctrlKey && !editable(e.target);

  // The Delete item of a list's menu: "Delete probe_1", "Delete 3 probes", or why it is off.
  function deleteItem(items, opts) {
    const o = opts || {};
    const n = items.length;
    const nouns = [...new Set(items.map((i) => i.noun || ""))];
    const noun = nouns.length === 1 && nouns[0] ? nouns[0] : o.noun || "items";
    const verb = o.verb || "Delete";
    return {
      id: "delete",
      label: n === 1 ? `${verb} ${items[0].label}` : n ? `${verb} ${n} ${noun}` : verb,
      shortcut: mac ? "⌫" : "Del",
      icon: o.icon || "",
      danger: true,
      disabled: !n,
      reason: n ? "" : o.reason || "",
    };
  }

  window.mallardContext = { open: (el, items, x, y, pick) => open(el, items, x, y, pick), close };
  window.mallardList = { select, click, context, isDelete, deleteItem, mac };
})();

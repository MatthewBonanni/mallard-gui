// Copying messages: any element with `data-copy` (its full text) copies by its copy button (`.copy-btn`), its
// context menu, or Cmd/Ctrl+C while it has focus. In a list marked `data-copy-list`, the selected items (`.sel`)
// copy together. A text selection or a field keeps the browser's own copy.
(() => {
  const ITEM = "[data-copy]";

  async function write(text) {
    try {
      await navigator.clipboard.writeText(text);
      return;
    } catch (e) { /* no permission, or an old engine: the selection way below */ }
    const area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.cssText = "position:fixed;left:-9999px;top:0";
    document.body.appendChild(area);
    area.select();
    try { document.execCommand("copy"); } finally { area.remove(); }
  }

  // An item and, when it is selected in a list, every selected item of that list, in order.
  function texts(item) {
    const list = item.closest("[data-copy-list]");
    if (list && item.classList.contains("sel")) {
      const sel = [...list.querySelectorAll(ITEM + ".sel")];
      if (sel.length > 1) return sel.map((el) => el.dataset.copy);
    }
    return [item.dataset.copy];
  }

  function flash(el) {
    if (!el) return;
    el.classList.add("copied");
    setTimeout(() => el.classList.remove("copied"), 1200);
  }

  function copy(item, feedback) {
    const all = texts(item).filter(Boolean);
    if (!all.length) return;
    write(all.join("\n\n"));
    flash(feedback || item);
  }

  function selectedText() {
    const sel = window.getSelection();
    return sel && !sel.isCollapsed && sel.toString().trim() !== "";
  }

  document.addEventListener("click", (e) => {
    const button = e.target.closest && e.target.closest(".copy-btn");
    if (!button) return;
    const item = button.closest(ITEM);
    if (!item) return;
    e.preventDefault();
    e.stopPropagation(); // the copy button does not also open what its row opens
    copy(item, button);
  }, true);

  document.addEventListener("contextmenu", (e) => {
    const item = e.target.closest && e.target.closest(ITEM);
    if (!item || item.closest("[data-menu]") || selectedText() || e.target.closest("input, textarea")) return;
    e.preventDefault();
    const n = texts(item).length;
    const label = n > 1 ? `Copy ${n} messages` : "Copy";
    window.mallardContext.open(item, [{ id: "copy", label }], e.clientX, e.clientY, () => copy(item));
  });

  document.addEventListener("keydown", (e) => {
    if (!(e.metaKey || e.ctrlKey) || e.key.toLowerCase() !== "c" || e.shiftKey || e.altKey) return;
    if (selectedText()) return;
    const at = document.activeElement;
    if (!at || at.closest("input, textarea, [contenteditable='true']")) return;
    let item = at.closest(ITEM);
    if (!item) {
      const list = at.closest("[data-copy-list]");
      item = list && list.querySelector(ITEM + ".sel");
    }
    if (!item) return;
    e.preventDefault();
    copy(item);
  });

  // A list's selection after a click on item `i` of a list of indices (menu.js's rules).
  const pick = (sel, i, e) => {
    sel = Array.isArray(sel) ? sel : [];
    return window.mallardList.select(sel, i, [...Array(Math.max(i, ...sel) + 1).keys()], e);
  };

  // After the details of item `i` are asked for: the highlighted entry of `selector` scrolled into view.
  function reveal(selector) {
    let tries = 0;
    const go = () => {
      const el = document.querySelector(selector);
      if (el) {
        el.scrollIntoView({ block: "center" });
        return;
      }
      if (++tries < 20) setTimeout(go, 50);
    };
    requestAnimationFrame(go);
  }

  // A control shown after the server's next update (a new entry's first required key): focused once it is there.
  function focus(selector) {
    let tries = 0;
    const go = () => {
      const el = document.querySelector(selector);
      if (el) {
        el.scrollIntoView({ block: "nearest" });
        el.focus();
        return;
      }
      if (++tries < 40) setTimeout(go, 50);
    };
    requestAnimationFrame(go);
  }

  window.mallardCopy = { write, pick, reveal, focus };
})();

// Image export (ui/image_export.py): the figure a button exports, measured as shown: the first visible match of
// its selector, in px, with the screen's pixel ratio.
(() => {
  function size(selector) {
    const shown = [...document.querySelectorAll(selector)].map((e) => e.getBoundingClientRect())
      .find((r) => r.width > 0 && r.height > 0);
    return { width: shown ? shown.width : 0, height: shown ? shown.height : 0, ratio: window.devicePixelRatio || 1 };
  }
  window.mallardImage = { size };
})();

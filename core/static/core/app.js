/* scanledger UI helpers. No inline scripts (strict Content-Security-Policy). */
(function () {
  "use strict";

  var ZOOM_KEY = "sl-zoom";
  var SPLIT_KEY = "sl-split";

  function zoom() {
    var z = parseFloat(sessionStorage.getItem(ZOOM_KEY) || "1");
    return isFinite(z) && z > 0 ? z : 1;
  }

  function applyViewer(root) {
    var page = (root || document).querySelector(".sl-page");
    if (!page) return;
    page.style.width = Math.round(zoom() * 100) + "%";
    var hl = page.querySelector(".sl-highlight");
    var w = parseFloat(page.dataset.width), h = parseFloat(page.dataset.height);
    if (hl && hl.dataset.box && w && h) {
      var b = hl.dataset.box.split(",").map(Number);
      var pad = 4;
      hl.style.left = ((b[0] - pad) / w * 100) + "%";
      hl.style.top = ((b[1] - pad) / h * 100) + "%";
      hl.style.width = ((b[2] + 2 * pad) / w * 100) + "%";
      hl.style.height = ((b[3] + 2 * pad) / h * 100) + "%";
      var wrap = page.parentElement;
      var img = page.querySelector("img");
      var center = function () {
        var top = hl.offsetTop - wrap.clientHeight / 3;
        var left = hl.offsetLeft - wrap.clientWidth / 4;
        wrap.scrollTo({ top: Math.max(0, top), left: Math.max(0, left) });
      };
      if (img && !img.complete) img.addEventListener("load", center, { once: true }); else center();
    }
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-zoom]");
    if (!btn) return;
    var step = parseInt(btn.dataset.zoom, 10);
    var z = step === 0 ? 1 : Math.min(4, Math.max(0.5, zoom() * (step > 0 ? 1.25 : 0.8)));
    sessionStorage.setItem(ZOOM_KEY, String(z));
    applyViewer(document);
  });

  document.addEventListener("change", function (e) {
    if (e.target.classList && e.target.classList.contains("sl-autosubmit")) {
      e.target.form.submit();
    }
  });

  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.target && e.target.id === "viewer") applyViewer(e.target);
  });

  // Resizable split between scan and fields (mouse and keyboard).
  function setSplit(pct) {
    var desk = document.querySelector(".sl-desk");
    if (!desk || window.innerWidth < 992) return;
    pct = Math.min(80, Math.max(30, pct));
    desk.style.gridTemplateColumns = pct + "% 8px minmax(320px, 1fr)";
    localStorage.setItem(SPLIT_KEY, String(pct));
  }

  function initSplit() {
    var divider = document.querySelector(".sl-divider");
    if (!divider) return;
    var saved = parseFloat(localStorage.getItem(SPLIT_KEY) || "60");
    setSplit(saved);
    divider.setAttribute("aria-valuenow", String(saved));
    divider.addEventListener("mousedown", function (e) {
      e.preventDefault();
      var desk = divider.parentElement;
      var rect = desk.getBoundingClientRect();
      function move(ev) { setSplit((ev.clientX - rect.left) / rect.width * 100); }
      function up() { document.removeEventListener("mousemove", move); document.removeEventListener("mouseup", up); }
      document.addEventListener("mousemove", move);
      document.addEventListener("mouseup", up);
    });
    divider.addEventListener("keydown", function (e) {
      var current = parseFloat(localStorage.getItem(SPLIT_KEY) || "60");
      if (e.key === "ArrowLeft") { setSplit(current - 2); e.preventDefault(); }
      if (e.key === "ArrowRight") { setSplit(current + 2); e.preventDefault(); }
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    applyViewer(document);
    initSplit();
  });
})();

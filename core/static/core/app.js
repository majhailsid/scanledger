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
    var w = parseFloat(page.dataset.width), h = parseFloat(page.dataset.height);
    if (!w || !h) return;
    page.querySelectorAll(".sl-mark").forEach(function (m) {
      var b = m.dataset.box.split(",").map(Number);
      var pad = 4;
      m.style.left = ((b[0] - pad) / w * 100) + "%";
      m.style.top = ((b[1] - pad) / h * 100) + "%";
      m.style.width = ((b[2] + 2 * pad) / w * 100) + "%";
      m.style.height = ((b[3] + 2 * pad) / h * 100) + "%";
    });
    var hl = page.querySelector(".sl-mark-selected");
    if (hl) {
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

  // "Mark a value": drag a box on the page, then choose the field the text inside it belongs in.
  var drawStart = null;

  function pagePoint(page, e) {
    var r = page.getBoundingClientRect();
    return { x: (e.clientX - r.left) / r.width, y: (e.clientY - r.top) / r.height };
  }

  function stopDrawing() {
    var viewer = document.getElementById("viewer");
    if (!viewer) return;
    viewer.classList.remove("sl-drawing");
    var btn = viewer.querySelector("[data-draw]");
    if (btn) btn.setAttribute("aria-pressed", "false");
    var box = viewer.querySelector(".sl-draw-box"), form = viewer.querySelector(".sl-mark-form");
    if (box) box.hidden = true;
    if (form) form.hidden = true;
    drawStart = null;
  }

  document.addEventListener("click", function (e) {
    var btn = e.target.closest("[data-draw]");
    if (btn) {
      var viewer = document.getElementById("viewer");
      if (viewer.classList.contains("sl-drawing")) { stopDrawing(); return; }
      viewer.classList.add("sl-drawing");
      btn.setAttribute("aria-pressed", "true");
      return;
    }
    if (e.target.closest("[data-draw-cancel]")) stopDrawing();
  });

  document.addEventListener("mousedown", function (e) {
    var page = e.target.closest(".sl-drawing .sl-page");
    if (!page || e.button !== 0) return;
    e.preventDefault();
    drawStart = pagePoint(page, e);
    var box = page.querySelector(".sl-draw-box");
    box.hidden = false;
    box.style.left = drawStart.x * 100 + "%"; box.style.top = drawStart.y * 100 + "%";
    box.style.width = "0"; box.style.height = "0";
  });

  document.addEventListener("mousemove", function (e) {
    if (!drawStart) return;
    var page = document.querySelector(".sl-drawing .sl-page");
    if (!page) return;
    var p = pagePoint(page, e), box = page.querySelector(".sl-draw-box");
    box.style.left = Math.min(p.x, drawStart.x) * 100 + "%";
    box.style.top = Math.min(p.y, drawStart.y) * 100 + "%";
    box.style.width = Math.abs(p.x - drawStart.x) * 100 + "%";
    box.style.height = Math.abs(p.y - drawStart.y) * 100 + "%";
  });

  document.addEventListener("mouseup", function (e) {
    if (!drawStart) return;
    var page = document.querySelector(".sl-drawing .sl-page");
    var start = drawStart;
    drawStart = null;
    if (!page) return;
    var p = pagePoint(page, e);
    var w = parseFloat(page.dataset.width), h = parseFloat(page.dataset.height);
    var x0 = Math.max(0, Math.min(p.x, start.x)), y0 = Math.max(0, Math.min(p.y, start.y));
    var x1 = Math.min(1, Math.max(p.x, start.x)), y1 = Math.min(1, Math.max(p.y, start.y));
    if ((x1 - x0) * w < 5 || (y1 - y0) * h < 5) { page.querySelector(".sl-draw-box").hidden = true; return; }
    var form = document.querySelector("#viewer .sl-mark-form");
    form.elements.x.value = Math.round(x0 * w); form.elements.y.value = Math.round(y0 * h);
    form.elements.w.value = Math.round((x1 - x0) * w); form.elements.h.value = Math.round((y1 - y0) * h);
    form.hidden = false;
    form.elements.target.focus();
  });

  document.addEventListener("keydown", function (e) { if (e.key === "Escape") stopDrawing(); });

  document.addEventListener("change", function (e) {
    if (e.target.classList && e.target.classList.contains("sl-autosubmit")) {
      e.target.form.submit();
    }
  });

  document.body.addEventListener("htmx:afterSwap", function (e) {
    if (e.target && e.target.id === "viewer") { stopDrawing(); applyViewer(e.target); }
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

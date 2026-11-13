/**
 * The review page's layout (templates/documents/review_form.html): the team's document and the
 * rubric as two panes with a draggable divider (from 992 px), tabs "Document | Scores" below it,
 * the section outline, and links from a rubric section to the document section of the same name.
 *
 * The divider position and the last tab are kept per person in localStorage (`review:divider`,
 * `review:tab`). Without a DOM this file only exports `normalizeTitle`, `findSection` and
 * `clampDivider`, which documents/tests/js/review_layout.cjs runs.
 */
(function (root) {
  "use strict";

  var MIN_PANE = 280;
  var STEP = 16;
  var DESKTOP = "(min-width: 992px)";
  var LINK_MS = 2000;

  // "2. ", "3.1 ", "2.", "iv) " at the start; a bare word made of roman letters ("Civil") is no number.
  var NUMBERING = /^\s*(?:\d+(?:\.\d+)*(?:[.)]\s*|\s+)|[ivxlc]+[.)]\s*)/;

  /** A section title as compared between rubric and document: no numbering, case or punctuation. */
  function normalizeTitle(text) {
    return String(text == null ? "" : text)
      .toLowerCase()
      .replace(NUMBERING, "")
      .replace(/[^\p{L}\p{N}\s]/gu, "")
      .replace(/\s+/g, " ")
      .trim();
  }

  /** The id of the first document block whose normalised title equals the rubric's, else null. */
  function findSection(rubricTitle, docBlocks) {
    var wanted = normalizeTitle(rubricTitle);
    if (!wanted) return null;
    for (var i = 0; i < docBlocks.length; i++) {
      if (normalizeTitle(docBlocks[i].title) === wanted) return docBlocks[i].id;
    }
    return null;
  }

  /** The document pane's width kept inside the window: both panes at least `min` wide. */
  function clampDivider(px, total, min) {
    min = min == null ? MIN_PANE : min;
    var max = total - min;
    if (max < min) return Math.round(total / 2);
    return Math.max(min, Math.min(max, px));
  }

  function remember(key, value) {
    try {
      localStorage.setItem(key, String(value));
    } catch (e) {
      /* storage blocked: the choice lasts for this page only */
    }
  }

  function recall(key) {
    try {
      return localStorage.getItem(key);
    } catch (e) {
      return null;
    }
  }

  function wireDivider(panes, divider) {
    var desktop = root.matchMedia(DESKTOP);
    var width = parseInt(recall("review:divider"), 10);
    if (isNaN(width)) width = null;

    function bounds() {
      var total = panes.clientWidth - divider.offsetWidth;
      var half = Math.round(total / 2);
      return { total: total, min: total < 2 * MIN_PANE ? half : MIN_PANE, max: total < 2 * MIN_PANE ? half : Math.round(total - MIN_PANE) };
    }

    // Nothing saved: half and half. The ARIA values always follow what is on screen.
    function apply() {
      var b = bounds();
      var px = clampDivider(width === null ? b.total / 2 : width, b.total);
      panes.style.setProperty("--doc-w", px + "px");
      divider.setAttribute("aria-valuenow", String(Math.round(px)));
      divider.setAttribute("aria-valuemin", String(b.min));
      divider.setAttribute("aria-valuemax", String(b.max));
    }

    function set(px, save) {
      width = clampDivider(px, bounds().total);
      apply();
      if (save) remember("review:divider", Math.round(width));
    }

    function current() {
      return parseInt(divider.getAttribute("aria-valuenow"), 10);
    }

    divider.addEventListener("pointerdown", function (e) {
      if (!desktop.matches) return;
      e.preventDefault();
      divider.setPointerCapture(e.pointerId);
      panes.classList.add("is-dragging");
    });
    divider.addEventListener("pointermove", function (e) {
      if (!divider.hasPointerCapture(e.pointerId)) return;
      set(e.clientX - panes.getBoundingClientRect().left - divider.offsetWidth / 2, false);
    });
    function stop(e) {
      if (!divider.hasPointerCapture(e.pointerId)) return;
      divider.releasePointerCapture(e.pointerId);
      panes.classList.remove("is-dragging");
      if (width !== null) remember("review:divider", Math.round(width));
    }
    divider.addEventListener("pointerup", stop);
    divider.addEventListener("pointercancel", stop);
    divider.addEventListener("keydown", function (e) {
      var b = bounds();
      var to = e.key === "ArrowLeft" ? current() - STEP
        : e.key === "ArrowRight" ? current() + STEP
        : e.key === "Home" ? b.min
        : e.key === "End" ? b.max
        : null;
      if (to === null) return;
      e.preventDefault();
      set(to, true);
    });
    root.addEventListener("resize", apply);
    apply();
  }

  function wireTabs(panes, tablist) {
    var tabs = Array.prototype.slice.call(tablist.querySelectorAll('[role="tab"]'));
    var scroll = {};
    var shown = null;

    function pane(name) {
      return panes.querySelector('[data-pane="' + name + '"]');
    }

    function show(name, save) {
      if (name === shown) return;
      // Each tab keeps its own place: the page scroll (phones) and the pane's own scroll.
      if (shown) scroll[shown] = { page: root.scrollY, pane: pane(shown).scrollTop };
      shown = name;
      tabs.forEach(function (tab) {
        var on = tab.dataset.tab === name;
        tab.setAttribute("aria-selected", on ? "true" : "false");
        tab.tabIndex = on ? 0 : -1;
        pane(tab.dataset.tab).classList.toggle("is-inactive", !on);
      });
      var saved = scroll[name] || { page: 0, pane: 0 };
      // `instant`: the page's CSS may set scroll-behavior: smooth, which would animate the restore.
      pane(name).scrollTo({ top: saved.pane, behavior: "instant" });
      root.scrollTo({ top: saved.page, behavior: "instant" });
      if (save) remember("review:tab", name);
    }

    tabs.forEach(function (tab, i) {
      tab.addEventListener("click", function () { show(tab.dataset.tab, true); });
      tab.addEventListener("keydown", function (e) {
        var to = e.key === "ArrowRight" ? i + 1 : e.key === "ArrowLeft" ? i - 1 : null;
        if (to === null || !tabs[to]) return;
        e.preventDefault();
        tabs[to].focus();
        show(tabs[to].dataset.tab, true);
      });
    });
    var last = recall("review:tab");
    show(last === "scores" ? "scores" : "document", false);
  }

  /** Scroll `target` to the top of `pane` (its own scroll, never the page). */
  function scrollPaneTo(pane, target) {
    if (pane.getClientRects().length === 0) return;
    var top = pane.scrollTop + target.getBoundingClientRect().top - pane.getBoundingClientRect().top;
    var sticky = pane.querySelector("[data-outline]");
    if (sticky) top -= sticky.offsetHeight;
    pane.scrollTo({ top: Math.max(0, top - 8), behavior: "smooth" });
  }

  function wireLinks(panes) {
    var docPane = panes.querySelector('[data-pane="document"]');
    if (!docPane) return;
    var blocks = Array.prototype.slice.call(docPane.querySelectorAll("[data-block-id]")).map(function (el) {
      return { id: el.dataset.blockId, title: el.dataset.blockTitle, el: el };
    });
    var timer = null;
    var lit = null;

    function highlight(el) {
      if (lit) lit.classList.remove("is-linked");
      clearTimeout(timer);
      lit = el;
      el.classList.add("is-linked");
      timer = setTimeout(function () { el.classList.remove("is-linked"); lit = null; }, LINK_MS);
    }

    function link(title) {
      var id = findSection(title, blocks);
      if (id === null) return;
      var block = blocks.filter(function (b) { return b.id === id; })[0];
      scrollPaneTo(docPane, block.el);
      highlight(block.el);
    }

    var scores = panes.querySelector('[data-pane="scores"]');
    // Only when focus moves into a different rubric section; moving about inside one leaves the
    // document where the reviewer is reading.
    var inside = null;
    scores.addEventListener("focusin", function (e) {
      var section = e.target.closest("[data-block-title]");
      if (!section || section === inside) return;
      inside = section;
      link(section.dataset.blockTitle);
    });
    scores.addEventListener("focusout", function (e) {
      if (inside && !(e.relatedTarget && inside.contains(e.relatedTarget))) inside = null;
    });
    // `toggle` does not bubble: listen while it travels down.
    scores.addEventListener("toggle", function (e) {
      var section = e.target.closest && e.target.closest("[data-block-title]");
      if (section && e.target.open) link(section.dataset.blockTitle);
    }, true);

    var outline = docPane.querySelector("[data-outline]");
    if (outline) {
      outline.addEventListener("click", function (e) {
        var a = e.target.closest("a[href^='#block-']");
        if (!a) return;
        e.preventDefault();
        var target = docPane.querySelector("[id='" + a.getAttribute("href").slice(1) + "']");
        if (target) {
          scrollPaneTo(docPane, target);
          highlight(target);
        }
      });
    }
  }

  /** "12 of 18 scored" follows the clicks: a question is scored when one of its numbers is checked. */
  function wireProgress(form, label) {
    function refresh() {
      var bars = form.querySelectorAll("fieldset.score-bar");
      var scored = 0;
      bars.forEach(function (bar) {
        if (bar.querySelector("input[type=radio]:checked")) scored++;
      });
      label.textContent = scored + " of " + bars.length + " scored";
    }
    ["change", "click"].forEach(function (type) {
      form.addEventListener(type, function () { setTimeout(refresh, 0); });
    });
  }

  function init(panes) {
    var divider = panes.querySelector("[data-divider]");
    var tablist = panes.querySelector('[role="tablist"]');
    if (divider) wireDivider(panes, divider);
    if (tablist) wireTabs(panes, tablist);
    wireLinks(panes);
    var form = document.querySelector("[data-review-form]");
    var label = document.querySelector("[data-review-progress]");
    if (form && label) wireProgress(form, label);
  }

  var api = {
    normalizeTitle: normalizeTitle, findSection: findSection, clampDivider: clampDivider,
    wireDivider: wireDivider,
  };
  if (typeof module !== "undefined" && module.exports) {
    module.exports = api;
    return;
  }
  var panes = document.querySelector("[data-review-panes]");
  if (panes) {
    var start = function () { init(panes); };
    if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
    else start();
  }
})(typeof window !== "undefined" ? window : globalThis);

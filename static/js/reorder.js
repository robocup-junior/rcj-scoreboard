// Drag-to-reorder: any [data-reorder-url] element becomes a Sortable.js
// target whose drops POST {"ordered_ids": [...]} (each item's data-pk as a
// number, or its data-key as a string) with the CSRF token from
// <meta name="csrf-token">. Requests are serialised per element: while one
// is in flight, later drops only update the pending snapshot and a single
// catch-up POST is sent when it settles. Any failure reloads the page so the
// DOM never drifts from the server state.
(function () {
  function getCSRFToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function readOrder(el) {
    return Array.from(el.querySelectorAll("[data-pk], [data-key]")).map((row) =>
      row.dataset.key !== undefined ? row.dataset.key : parseInt(row.dataset.pk, 10),
    );
  }

  function sameOrder(a, b) {
    if (!a || !b || a.length !== b.length) return false;
    for (let i = 0; i < a.length; i++) if (a[i] !== b[i]) return false;
    return true;
  }

  async function postOrder(url, orderedIds) {
    return fetch(url, {
      method: "POST",
      credentials: "same-origin",
      headers: { "Content-Type": "application/json", "X-CSRFToken": getCSRFToken() },
      body: JSON.stringify({ ordered_ids: orderedIds }),
    });
  }

  async function flush(el) {
    const url = el.dataset.reorderUrl;
    try {
      while (el.__pendingOrder && !sameOrder(el.__pendingOrder, el.__lastSent)) {
        const toSend = el.__pendingOrder;
        el.__lastSent = toSend;
        let response;
        try {
          response = await postOrder(url, toSend);
        } catch {
          window.location.reload();
          return;
        }
        if (!response.ok) {
          window.location.reload();
          return;
        }
      }
    } finally {
      // Always clear, or an unexpected throw would leave drops unsent forever.
      el.dataset.reorderPending = "";
    }
  }

  function wireReorder(el) {
    const url = el.dataset.reorderUrl;
    if (!url || typeof Sortable === "undefined") return;
    el.__lastSent = null;
    el.__pendingOrder = null;
    Sortable.create(el, {
      animation: 150,
      handle: ".bi-grip-vertical",
      onEnd: function () {
        el.__pendingOrder = readOrder(el);
        if (el.dataset.reorderPending === "1") return;
        el.dataset.reorderPending = "1";
        flush(el).catch(() => window.location.reload());
      },
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-reorder-url]").forEach(wireReorder);
  });
})();

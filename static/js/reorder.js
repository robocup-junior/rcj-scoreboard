// Shared reorder handler (issue #11).
//
// Any element with data-reorder-url becomes a Sortable.js target.
// Its onEnd handler POSTs {"ordered_ids": [...]} with X-CSRFToken
// from the <meta name="csrf-token"> tag.
//
// Request serialisation (per element):
//   - A reorder POST is in flight iff el.dataset.reorderPending === "1".
//   - While a request is in flight, further drops only update the
//     "pending" snapshot (el.__pendingOrder) without firing a POST.
//   - When the in-flight request settles, if pending order !== the
//     order we just saved, we fire one catch-up POST for the latest.
// This avoids two failure modes of the naive fire-on-every-drop design:
//   * overlapping fetches committing out of order (stale last-writer);
//   * an in-flight POST being cancelled by navigation leaving the DOM
//     and DB out of sync.
//
// On a non-2xx or network error we reload the page to re-sync the
// DOM with the (unchanged or unknown) server state.

(function () {
  function getCSRFToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function readOrder(el) {
    return Array.from(el.querySelectorAll("[data-pk]")).map(
      (row) => parseInt(row.dataset.pk, 10),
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
      headers: {
        "Content-Type": "application/json",
        "X-CSRFToken": getCSRFToken(),
      },
      body: JSON.stringify({ ordered_ids: orderedIds }),
    });
  }

  async function flush(el) {
    const url = el.dataset.reorderUrl;
    try {
      // Loop until the latest pending order has been sent.
      while (
        el.__pendingOrder &&
        !sameOrder(el.__pendingOrder, el.__lastSent)
      ) {
        const toSend = el.__pendingOrder;
        el.__lastSent = toSend;
        let response;
        try {
          response = await postOrder(url, toSend);
        } catch {
          // Network failure - DOM may not reflect server state. Reload.
          window.location.reload();
          return;
        }
        if (!response.ok) {
          window.location.reload();
          return;
        }
      }
    } finally {
      // Always clear the pending flag. Without this, an unexpected
      // throw mid-loop would leave reorderPending="1" permanently
      // and subsequent drags would silently update the pending
      // order without ever being sent.
      el.dataset.reorderPending = "";
    }
  }

  function wireReorder(el) {
    const url = el.dataset.reorderUrl;
    if (!url || typeof Sortable === "undefined") {
      return;
    }
    el.__lastSent = null;
    el.__pendingOrder = null;
    Sortable.create(el, {
      animation: 150,
      handle: ".bi-grip-vertical",
      onEnd: function () {
        el.__pendingOrder = readOrder(el);
        if (el.dataset.reorderPending === "1") {
          // A flush is already running; it will pick up the new
          // pending order when the current POST settles.
          return;
        }
        el.dataset.reorderPending = "1";
        // flush() returns a Promise. Attach a catch so any
        // unexpected rejection reloads the page rather than leaving
        // the DOM and DB silently out of sync.
        flush(el).catch(() => window.location.reload());
      },
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll("[data-reorder-url]").forEach(wireReorder);
  });
})();

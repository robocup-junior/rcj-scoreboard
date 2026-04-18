// Shared reorder handler (issue #11).
//
// Any <ul>/<ol>/<tbody> with id="league-list" or id="stage-list"
// (or any element with data-reorder-url set) gets a Sortable
// instance whose onEnd handler POSTs {"ordered_ids": [...]} to
// the URL in data-reorder-url, using the CSRF meta tag as
// X-CSRFToken. On 204 we do nothing (the DOM already reflects
// the new order). On 4xx we reload the page to re-sync.

(function () {
  function getCSRFToken() {
    const meta = document.querySelector('meta[name="csrf-token"]');
    return meta ? meta.content : "";
  }

  function wireReorder(el) {
    const url = el.dataset.reorderUrl;
    if (!url || typeof Sortable === "undefined") {
      return;
    }
    Sortable.create(el, {
      animation: 150,
      handle: ".bi-grip-vertical",
      onEnd: async function () {
        const orderedIds = Array.from(el.querySelectorAll("[data-pk]")).map(
          (row) => parseInt(row.dataset.pk, 10),
        );
        try {
          const response = await fetch(url, {
            method: "POST",
            credentials: "same-origin",
            headers: {
              "Content-Type": "application/json",
              "X-CSRFToken": getCSRFToken(),
            },
            body: JSON.stringify({ ordered_ids: orderedIds }),
          });
          if (!response.ok) {
            window.location.reload();
          }
        } catch {
          // Network failure (offline, DNS, TLS). The server never
          // received the POST; reload so the DOM re-syncs with the
          // (unchanged) server state.
          window.location.reload();
        }
      },
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document
      .querySelectorAll("[data-reorder-url]")
      .forEach(wireReorder);
  });
})();

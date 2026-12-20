/* A room added from a calendar item (templates/locations/saved.html): tell the calendar item's tab
 * (static/js/add_events.js ticks it there) and close this one once that tab says it took the
 * room. Without that answer (the tab is gone, or shows the item page loaded again since) the
 * page stays, with its link back. */
(function () {
  const node = document.getElementById('loc-added');
  if (!node || !window.opener || window.opener.closed) return;
  const added = JSON.parse(node.textContent);
  window.addEventListener('message', (e) => {
    const d = e.data || {};
    if (e.origin === location.origin && e.source === window.opener
      && d.type === 'rcj:location-taken' && d.id === added.id) window.close();
  });
  window.opener.postMessage(added, location.origin);
})();

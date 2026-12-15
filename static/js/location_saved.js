/* A room added from a calendar item (templates/locations/saved.html): tell the calendar item's tab
 * (static/js/add_events.js ticks it there) and close this one. With that tab gone the page
 * stays, with its link back. */
(function () {
  const node = document.getElementById('loc-added');
  if (!node || !window.opener || window.opener.closed) return;
  window.opener.postMessage(JSON.parse(node.textContent), location.origin);
  window.close();
})();

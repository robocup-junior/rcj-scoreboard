/* New event: picking an event category preselects its default Scheduling (the user may change it). */
(function () {
  var kind = document.querySelector('[data-scheduling-defaults]');
  var radios = document.querySelectorAll('input[name="scheduling"]');
  if (!kind || !radios.length) return;
  var defaults = {};
  try { defaults = JSON.parse(kind.getAttribute('data-scheduling-defaults') || '{}'); } catch (e) { return; }
  function apply() {
    var first = document.querySelector('input[name="categories"]:checked');
    var want = defaults[first ? first.value : ''] || '';
    radios.forEach(function (r) { r.checked = r.value === want; });
  }
  document.addEventListener('change', function (e) { if (e.target && e.target.name === 'categories') apply(); });
  if (!radios.length || !Array.prototype.some.call(radios, function (r) { return r.checked; })) apply();
})();

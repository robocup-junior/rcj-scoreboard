/* New event: picking an event category preselects its default Scheduling (the user may change it). */
(function () {
  var kind = document.getElementById('id_kind');
  var radios = document.querySelectorAll('input[name="scheduling"]');
  if (!kind || !radios.length) return;
  var defaults = {};
  try { defaults = JSON.parse(kind.getAttribute('data-scheduling-defaults') || '{}'); } catch (e) { return; }
  function apply() {
    var want = defaults[kind.value] || '';
    radios.forEach(function (r) { r.checked = r.value === want; });
  }
  kind.addEventListener('change', apply);
  if (!radios.length || !Array.prototype.some.call(radios, function (r) { return r.checked; })) apply();
})();

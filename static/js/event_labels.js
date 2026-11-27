/* Picking an event category preselects its default Scheduling (the user may change it). */
(function () {
  var kind = document.querySelector('[data-scheduling-defaults]');
  var select = document.querySelector('select[name="scheduling"]');
  if (!kind || !select) return;
  var defaults = {};
  try { defaults = JSON.parse(kind.getAttribute('data-scheduling-defaults') || '{}'); } catch (e) { return; }
  document.addEventListener('change', function (e) {
    if (!e.target || e.target.name !== 'categories') return;
    var first = document.querySelector('input[name="categories"]:checked');
    select.value = defaults[first ? first.value : ''] || '';
  });
})();

/* Picking an event category preselects its default Scheduling (the user may change it). */
(function () {
  var kind = document.querySelector('[data-scheduling-defaults]');
  var boxes = document.querySelectorAll('input[name="scheduling"]');
  if (!kind || !boxes.length) return;
  var defaults = {};
  try { defaults = JSON.parse(kind.getAttribute('data-scheduling-defaults') || '{}'); } catch (e) { return; }
  var list = boxes[0].closest('[data-picklist]');
  document.addEventListener('change', function (e) {
    if (!e.target || e.target.name !== 'categories') return;
    var first = document.querySelector('input[name="categories"]:checked');
    var want = defaults[first ? first.value : ''] || '';
    boxes.forEach(function (b) { b.checked = b.value === want; });
    if (list && list.picklist) list.picklist.refresh();
  });
})();

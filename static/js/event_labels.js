/* New event: picking the category Avoid or Try to avoid ticks its label (the user may untick it). */
(function () {
  var kind = document.getElementById('id_kind');
  var boxes = document.querySelectorAll('input[name="labels"]');
  if (!kind || !boxes.length) return;
  var preset = { blocked: 'avoid', soft: 'try_to_avoid' };
  kind.addEventListener('change', function () {
    var want = preset[kind.value];
    if (!want) return;
    boxes.forEach(function (b) { if (b.value === want) b.checked = true; });
  });
})();

/* The Links list of a tile's edit page: a link's count box shows only while its input is picked.
 * The server renders the boxes of unpicked links hidden; this adds and removes them as the pick
 * list changes (its rows are checkboxes named link_inputs). */
(function () {
  document.querySelectorAll('form').forEach(function (form) {
    var boxes = form.querySelectorAll('[data-count-for]');
    if (!boxes.length) { return; }
    form.addEventListener('change', function (e) {
      var tick = e.target;
      if (!tick || tick.name !== 'link_inputs') { return; }
      boxes.forEach(function (box) {
        if (box.dataset.countFor === tick.value) { box.hidden = !tick.checked; }
      });
    });
  });
})();

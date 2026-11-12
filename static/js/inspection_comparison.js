document.querySelectorAll('[data-compare-toggle]').forEach(function (button) {
  button.addEventListener('click', function () {
    const open = button.getAttribute('aria-expanded') !== 'true';
    button.setAttribute('aria-expanded', String(open));
    const panel = button.closest('[data-inspection-comparison]');
    panel.querySelectorAll('[data-comparison-cell]').forEach(function (cell) { cell.hidden = !open; });
    button.textContent = open ? 'Hide the comparison' : button.dataset.compareLabel;
    panel.querySelector('[data-compare-state]').textContent = open ?
      'The record columns did not change.' : 'Showing the record as recorded.';
  });
});

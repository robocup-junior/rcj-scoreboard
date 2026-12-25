// The red box for deleting a checklist in use: the "This will disable" lines only apply while
// "No inspections" is picked in the replacement pick list, and the page arrives at the box (after
// page_behaviours.js has put the page back where Delete was pressed). Without JavaScript the lines
// stay and the anchor scrolls.
document.querySelectorAll('[data-delete-dialog]').forEach(function (box) {
  const lines = box.querySelector('[data-disable-lines]');
  function sync() {
    const picked = box.querySelector('input[name="replacement"]:checked');
    lines.hidden = !!picked && picked.value !== 'none';
  }
  box.addEventListener('change', sync);
  sync();
  window.addEventListener('pageshow', function () {
    requestAnimationFrame(function () {
      requestAnimationFrame(function () {
        box.scrollIntoView({ block: 'nearest' });
        const field = box.querySelector('[data-pl-pop-btn]:not([hidden])')
          || box.querySelector('input[name="replacement"]:checked');
        if (field) field.focus({ preventScroll: true });
      });
    });
  });
});

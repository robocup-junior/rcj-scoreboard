/* A save that came back with warnings: put the keyboard on them. */
(() => {
  const errors = document.querySelector('[data-schedule-errors]');
  if (errors) errors.focus({preventScroll: true});
})();

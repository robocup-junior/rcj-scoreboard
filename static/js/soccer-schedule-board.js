/* Native forms remain usable without this timetable enhancement. */
(() => {
  const board = document.querySelector('[data-schedule-board]');
  if (board) {
    const checks = [...board.querySelectorAll('[data-match-select]')];
    const batch = document.querySelector('[data-batch-form]');
    if (batch) {
      const all = document.querySelector('[data-select-all]');
      const clear = document.querySelector('[data-clear-selection]');
      const count = document.querySelector('[data-selection-count]');
      const submit = document.querySelector('[data-batch-submit]');
      const preview = document.querySelector('[data-batch-preview]');
      const hint = document.querySelector('[data-selection-hint]');
      const stale = board.hasAttribute('data-stale-schedule');
      document.querySelector('[data-select-all-control]').hidden = checks.length === 0;
      function updateSelection() {
        const selected = checks.filter((check) => check.checked);
        count.textContent = `${selected.length} selected`;
        all.checked = checks.length > 0 && selected.length === checks.length;
        all.indeterminate = selected.length > 0 && selected.length < checks.length;
        clear.hidden = selected.length === 0;
        submit.disabled = selected.length === 0 || stale;
        if (preview) preview.disabled = selected.length === 0 || stale;
        submit.textContent = selected.length ? `Shift ${selected.length} ${selected.length === 1 ? 'match' : 'matches'}` : 'Shift selected';
        batch.dataset.hasSelection = String(selected.length > 0);
        hint.textContent = stale
          ? 'Reload the latest schedule before shifting these matches.'
          : selected.length
            ? 'Use a negative number to start earlier. All selected matches move together.'
            : checks.length ? 'Select scheduled matches below to shift them together.' : 'Set a time and field on a match before shifting it.';
        checks.forEach((check) => check.closest('[data-schedule-row]').classList.toggle('is-selected', check.checked));
      }
      checks.forEach((check) => check.addEventListener('change', updateSelection));
      all.addEventListener('change', () => {
        checks.forEach((check) => { check.checked = all.checked; });
        updateSelection();
      });
      clear.addEventListener('click', () => {
        checks.forEach((check) => { check.checked = false; });
        updateSelection();
        all.focus();
      });
      batch.addEventListener('submit', (event) => {
        if (!checks.some((check) => check.checked) || stale) {
          event.preventDefault();
          hint.textContent = stale ? 'Reload the latest schedule first.' : 'Select at least one scheduled match below.';
          checks[0]?.focus();
        }
      });
      updateSelection();
    }
    board.querySelectorAll('[data-quick-edit-toggle]').forEach((toggle) => {
      const editor = document.getElementById(toggle.getAttribute('aria-controls'));
      const row = toggle.closest('[data-schedule-row]');
      function closeEditor({reset = false} = {}) {
        if (reset) {
          editor.querySelector('form').reset();
          editor.querySelector('form').dispatchEvent(new Event('schedule:reset'));
        }
        editor.hidden = true;
        toggle.setAttribute('aria-expanded', 'false');
        row.classList.remove('is-editing');
        toggle.focus({preventScroll: true});
      }
      toggle.addEventListener('click', (event) => {
        event.preventDefault();
        if (!editor.hidden) return closeEditor();
        editor.hidden = false;
        toggle.setAttribute('aria-expanded', 'true');
        row.classList.add('is-editing');
        editor.querySelector('input:not([type="hidden"])')?.focus({preventScroll: true});
      });
      editor.querySelector('[data-close-editor]')?.addEventListener('click', () => closeEditor({reset: true}));
      editor.addEventListener('keydown', (event) => {
        if (event.key === 'Escape') {
          event.preventDefault();
          closeEditor();
        }
      });
    });
  }
  const errors = document.querySelector('[data-schedule-errors]');
  if (errors) errors.focus({preventScroll: true});
})();

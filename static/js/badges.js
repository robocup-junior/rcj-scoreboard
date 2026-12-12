// Post the picked badges and the size to the server; the PDF it returns is the preview.
(() => {
  const form = document.getElementById('badge-settings');
  const picker = document.getElementById('badge-picker');
  const picks = document.getElementById('badge-picks');
  const single = document.getElementById('id_one_per_page');
  const paperControls = document.getElementById('badge-paper-controls');
  const count = document.getElementById('badge-count');
  const open = document.querySelector('button[form="badge-settings"]');
  const total = picks.value ? picks.value.split(',').length : 0;
  let timer = null;

  function refresh() {
    clearTimeout(timer);
    // Hidden paper fields stay out of the check and the post; the server keeps the saved ones.
    paperControls.hidden = paperControls.disabled = single.checked;
    const chosen = picks.value ? picks.value.split(',').length : 0;
    open.disabled = !chosen || !form.checkValidity();
    if (!chosen) {
      count.textContent = 'Select at least one badge.';
      return;
    }
    count.textContent = chosen + ' of ' + total + ' selected';
    if (!form.checkValidity()) {
      count.textContent += ' · Check the badge and paper dimensions.';
      return;
    }
    // Typing a size posts once it settles, not on every keystroke.
    timer = setTimeout(() => form.requestSubmit(), 400);
  }

  picker.addEventListener('picklist:change', event => {
    picks.value = event.detail.values.join(',');
    refresh();
  });
  form.addEventListener('input', refresh);
  refresh();
})();

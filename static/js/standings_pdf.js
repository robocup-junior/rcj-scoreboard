// The server prints the same image the host sees. All four coordinates are page percentages.
(function () {
  'use strict';
  const form = document.querySelector('[data-pdf-form]');
  const sheet = document.querySelector('[data-pdf-sheet]');
  if (!sheet) return;
  const box = sheet.querySelector('[data-pdf-box]');
  const place = (values) => {
    ['left', 'top', 'width', 'height'].forEach((key, i) => { box.style[key] = values[i] + '%'; });
  };
  if (!form) { place(JSON.parse(box.dataset.saved)); return; }

  const fields = form.querySelector('fieldset');
  const inputs = [...fields.querySelectorAll('input')];
  const upload = form.elements.artwork;
  const note = form.querySelector('[data-pdf-status]');
  const image = sheet.querySelector('img');
  const branded = document.querySelector('[data-branded]');
  const show = (message, error = false) => {
    note.classList.toggle('text-danger', error);
    note.textContent = message;
  };
  function edit() {
    place(inputs.map(input => input.valueAsNumber || 0));
    if (branded) branded.hidden = true;
    show('Save the template to use this placement.');
  }
  form.hidden = false;
  sheet.classList.add('editable');
  place(inputs.map(input => input.value));
  fields.addEventListener('input', edit);

  const percent = n => Math.round(Math.max(0, Math.min(1, n)) * 1000) / 10;
  function point(event) {
    const rect = sheet.getBoundingClientRect();
    return [percent((event.clientX - rect.left) / rect.width),
            percent((event.clientY - rect.top) / rect.height)];
  }
  let start;
  sheet.addEventListener('pointerdown', event => {
    if (!event.isPrimary || event.button !== 0 || fields.disabled) return;
    sheet.setPointerCapture(event.pointerId);
    start = point(event);
  });
  function draw(event) {
    if (!start || !sheet.hasPointerCapture(event.pointerId)) return;
    const [x, y] = point(event);
    const [left, top] = start;
    const values = [Math.min(left, x), Math.min(top, y), Math.abs(x - left), Math.abs(y - top)];
    inputs.forEach((input, i) => { input.value = values[i].toFixed(1); });
    edit();
  }
  sheet.addEventListener('pointermove', draw);
  sheet.addEventListener('pointerup', draw);
  sheet.addEventListener('lostpointercapture', () => { start = null; });

  // Multipart rather than JSON: the file stays in the picker until the placement is saved.
  async function send(action) {
    const data = new FormData(form);
    data.set('action', action);
    upload.disabled = fields.disabled = true;
    show(action === 'preview' ? 'Loading page…' : 'Saving template…');
    try {
      const response = await fetch(form.action, { method: 'POST', body: data });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        show(body.error || 'Could not use that template. Reload and try again.', true);
        return;
      }
      if (action === 'save') {
        if ((await response.json()).ok) location.reload();
        return;
      }
      if (response.headers.get('Content-Type') !== 'image/png') throw new Error();
      const url = URL.createObjectURL(await response.blob());
      image.onload = () => URL.revokeObjectURL(url);
      image.src = url;
      sheet.hidden = false;
      document.querySelector('[data-pdf-hint]').hidden = true;
      edit();
    } catch {
      show('Could not reach the server. Try again.', true);
    } finally {
      upload.disabled = false;
      fields.disabled = sheet.hidden;
    }
  }
  upload.addEventListener('change', () => {
    if (upload.files.length) send('preview');
    else location.reload();
  });
  form.addEventListener('submit', event => { event.preventDefault(); send('save'); });
})();

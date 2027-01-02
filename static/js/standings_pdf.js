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

  const fields = form.querySelector('[data-box-fields]');
  const inputs = [...fields.querySelectorAll('input')];
  const signs = form.hasAttribute('data-signs');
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
    show(signs ? '' : gettext('Save the template to use this placement.'));
  }
  if (signs) {
    // The form's first button downloads the plain PDF. Enter here edits the artwork.
    fields.addEventListener('keydown', event => {
      if (event.key === 'Enter' && event.target.matches('input')) {
        event.preventDefault();
        form.requestSubmit(fields.querySelector('button[value="branded"]'));
      }
    });
    const kinds = JSON.parse(document.getElementById('sign-kinds').textContent);
    const fallback = { Times: 'serif', Courier: 'monospace' };
    const updateBatch = () => {
      const font = form.elements.font.value;
      const first = form.querySelector('input[name="sign"]:checked');
      document.querySelectorAll('[data-sign-sample]').forEach(sample => {
        sample.hidden = !first;
        if (!first) return;
        sample.dataset.kind = kinds[first.value];
        const name = sample.querySelector('strong');
        name.textContent = first.labels[0].textContent;
        name.style.color = form.elements.name_color.value;
        sample.style.fontFamily = font + ', ' + (fallback[font] || 'sans-serif');
        sample.style.color = form.elements.accent_color.value;
      });
      form.querySelectorAll('button[name="action"]').forEach(button => { button.disabled = !first; });
    };
    form.querySelector('[data-sign-style]').addEventListener('input', updateBatch);
    form.addEventListener('picklist:change', updateBatch);
    updateBatch();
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

  // A stale page keeps its draft on screen, locked: the newest version opens in a new tab.
  let stale = false;
  function refuseStale(message) {
    stale = true;
    show(message, true);
    window.rcj.dialog.info({ title: gettext('Changed meanwhile'), body: message, latest: true, action: pgettext('button', 'Close') });
  }

  // Keep the upload and selection in place if the server refuses a box or a batch.
  async function send(action) {
    const data = new FormData(form);
    data.set('action', action);
    if (action === 'plain') data.delete('artwork');
    if (action === 'preview') {
      // Never offer the previous sheet with a replacement file that failed to load.
      sheet.hidden = true;
      document.querySelector('[data-pdf-hint]').hidden = false;
    }
    upload.disabled = fields.disabled = true;
    show(action === 'preview' ? gettext('Loading page…') : signs ? gettext('Preparing signs…') : gettext('Saving template…'));
    try {
      const response = await fetch(window.location.href, { method: 'POST', body: data });
      if (!response.ok) {
        const body = await response.json().catch(() => ({}));
        if (body.stale) refuseStale(body.error);
        else show(body.error || gettext('Could not use that template. Reload and try again.'), true);
        return;
      }
      if (action === 'save') {
        if ((await response.json()).ok) location.reload();
        return;
      }
      if (signs && action !== 'preview') {
        if (response.headers.get('Content-Type') !== 'application/pdf') throw new Error();
        const link = document.createElement('a');
        link.href = URL.createObjectURL(await response.blob());
        link.download = 'venue-signs.pdf';
        link.click();
        setTimeout(() => URL.revokeObjectURL(link.href), 1000);
        show('');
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
      show(gettext('Could not reach the server. Try again.'), true);
    } finally {
      upload.disabled = stale;
      fields.disabled = stale || sheet.hidden;
    }
  }
  upload.addEventListener('change', () => {
    if (upload.files.length) send('preview');
    else location.reload();
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    send(signs ? event.submitter?.value || 'plain' : 'save');
  });
})();

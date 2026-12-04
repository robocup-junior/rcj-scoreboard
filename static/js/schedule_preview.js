/* Inline conflict checks use the same server validator as saving. */
(() => {
  document.querySelectorAll('[data-schedule-form]').forEach((form) => {
    const output = form.querySelector('[data-schedule-preview]');
    let timer;
    let pending;
    let requestNumber = 0;
    function show(state, title, detail, errors = [], overlaps = []) {
      output.dataset.state = state;
      output.replaceChildren();
      const mark = document.createElement('span');
      mark.className = 'soccer-preview-mark';
      mark.setAttribute('aria-hidden', 'true');
      mark.textContent = {valid: '✓', invalid: '!', pending: '…', unavailable: '!', idle: '○'}[state];
      const body = document.createElement('div');
      const heading = document.createElement('strong');
      heading.textContent = title;
      body.append(heading);
      if (detail) {
        const text = document.createElement('p');
        text.textContent = detail;
        body.append(text);
      }
      if (errors.length) {
        const list = document.createElement('ul');
        errors.forEach((error) => {
          const item = document.createElement('li');
          item.textContent = error;
          list.append(item);
        });
        body.append(list);
      }
      if (overlaps.length) {
        const links = document.createElement('div');
        links.className = 'soccer-conflict-links';
        const label = document.createElement('span');
        label.textContent = 'Overlaps with';
        links.append(label);
        overlaps.forEach((match) => {
          const link = document.createElement('a');
          link.href = match.url;
          link.textContent = match.code;
          link.className = 'btn btn-sm';
          links.append(link);
        });
        body.append(links);
      }
      output.append(mark, body);
    }
    async function preview() {
      pending?.abort();
      const sequence = ++requestNumber;
      pending = new AbortController();
      output.removeAttribute('aria-busy');
      if (!form.querySelector('[name="scheduled_start"]').value || !form.querySelector('[name="field"]:checked')) {
        show('idle', 'Choose a time and field', 'Then check this slot against the rest of the schedule.');
        return;
      }
      show('pending', 'Checking this slot…', 'Looking for field, team and referee conflicts.');
      output.setAttribute('aria-busy', 'true');
      try {
        // Named form controls can shadow properties such as `action`.
        const previewUrl = new URL(form.getAttribute('action'), window.location.href);
        previewUrl.searchParams.set('preview', '1');
        const response = await fetch(previewUrl, {
          method: 'POST', body: new FormData(form), signal: pending.signal,
          credentials: 'same-origin', headers: {'Accept': 'application/json'},
        });
        if (!response.ok) throw new Error('preview failed');
        const result = await response.json();
        if (sequence !== requestNumber) return;
        if (result.valid) show('valid', 'No scheduling conflicts found', 'These changes fit the current schedule.');
        else show('invalid', 'This slot needs attention', 'Your changes have not been saved.', result.errors, result.overlaps);
      } catch (error) {
        if (error.name !== 'AbortError' && sequence === requestNumber) {
          show('unavailable', 'Conflict check unavailable', 'Try Check conflicts again. Saving still checks the schedule before making changes.');
        }
      } finally {
        if (sequence === requestNumber) output.removeAttribute('aria-busy');
      }
    }
    form.addEventListener('input', () => {
      clearTimeout(timer);
      pending?.abort();
      ++requestNumber;
      timer = setTimeout(preview, 300);
    });
    // The button may sit in an action row outside the form (form="…"): it is one of its elements.
    [...form.elements].find((el) => el.matches('[data-preview-button]'))?.addEventListener('click', (event) => {
      event.preventDefault();
      clearTimeout(timer);
      preview();
    });
    form.addEventListener('schedule:reset', () => {
      clearTimeout(timer);
      pending?.abort();
      ++requestNumber;
      output.removeAttribute('aria-busy');
      show('idle', 'Check before you save', 'Time, field and referees are checked as you edit.');
    });
  });
})();

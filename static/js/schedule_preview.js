/* Inline conflict checks use the same server validator as saving. */
(() => {
  document.querySelectorAll('[data-schedule-form]').forEach((form) => {
    const output = form.querySelector('[data-schedule-preview]');
    let timer;
    let pending;
    async function preview() {
      pending?.abort();
      pending = new AbortController();
      output.textContent = 'Checking conflicts…';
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
        output.replaceChildren();
        output.className = result.valid ? 'alert alert-success' : 'alert alert-danger';
        if (result.valid) output.textContent = 'No scheduling conflicts found.';
        else {
          const list = document.createElement('ul');
          result.errors.forEach((error) => {
            const item = document.createElement('li');
            item.textContent = error;
            list.append(item);
          });
          output.append(list);
          if (result.overlaps?.length) {
            const heading = document.createElement('p');
            heading.textContent = 'Conflicting matches:';
            output.append(heading);
            result.overlaps.forEach((match) => {
              const link = document.createElement('a');
              link.href = match.url;
              link.textContent = match.code;
              link.className = 'btn btn-sm';
              output.append(link);
            });
          }
        }
      } catch (error) {
        if (error.name !== 'AbortError') {
          output.className = 'alert alert-warning';
          output.textContent = 'Could not check conflicts. Save schedule to validate your changes.';
        }
      }
    }
    form.addEventListener('input', () => {
      clearTimeout(timer);
      timer = setTimeout(preview, 300);
    });
    form.querySelector('[data-preview-button]')?.addEventListener('click', (event) => {
      event.preventDefault();
      clearTimeout(timer);
      preview();
    });
  });
})();

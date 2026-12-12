// Page through the same sheets that the browser prints.
(() => {
  const form = document.getElementById('badge-settings');
  const preview = document.querySelector('.badge-preview');
  const picker = document.getElementById('badge-picker');
  const tags = [...preview.querySelectorAll('.name-tag')];
  const single = document.getElementById('badge-single');
  const paperControls = document.getElementById('badge-paper-controls');
  const paper = document.getElementById('badge-paper');
  const count = document.getElementById('badge-count');
  const previous = document.getElementById('badge-previous');
  const next = document.getElementById('badge-next');
  const print = document.querySelector('button[form="badge-settings"]');
  let selected = tags;
  let page = 0;

  function fit(scope) {
    // At small sizes or with long names, shrink only the badges that need it.
    let faces = [...scope.querySelectorAll('.tag-face')];
    faces.forEach(face => face.style.removeProperty('font-size'));
    for (let size = 95; size >= 35; size -= 5) {
      faces = faces.filter(face => face.scrollHeight > face.clientHeight);
      if (!faces.length) break;
      faces.forEach(face => face.style.fontSize = 'min(' + size * .05 + 'cqw, ' + size * .08 + 'cqh)');
    }
  }

  function showPage(index) {
    const sheets = preview.children;
    if (!sheets.length) return;
    sheets[page].classList.remove('current');
    page = index;
    const sheet = sheets[page];
    sheet.classList.add('current');
    sheet.style.zoom = Math.min(1, preview.clientWidth / sheet.offsetWidth);
    previous.disabled = page === 0;
    next.disabled = page === sheets.length - 1;
    count.textContent = selected.length + ' of ' + tags.length + ' selected · Page ' +
      (page + 1) + ' of ' + sheets.length;
    fit(sheet);
  }

  function layout() {
    paperControls.hidden = paperControls.disabled = single.checked;
    preview.replaceChildren();
    print.disabled = previous.disabled = next.disabled = true;
    if (!selected.length) {
      count.textContent = 'Select at least one person.';
      return;
    }
    if (!form.checkValidity()) {
      count.textContent = 'Check the badge and paper dimensions.';
      return;
    }
    // Count in tenths of a millimetre so exact fits survive decimal rounding.
    const size = id => Math.round(document.getElementById(id).valueAsNumber * 10);
    const width = size('badge-width');
    const height = size('badge-height');
    const paperW = single.checked ? width : size('paper-width');
    const paperH = single.checked ? height : size('paper-height');
    const margin = single.checked ? 0 : size('paper-margin');
    const columns = Math.floor((paperW - 2 * margin) / width);
    const rows = Math.floor((paperH - 2 * margin) / height);
    if (columns < 1 || rows < 1) {
      count.textContent = 'The badge does not fit. Check the paper size and margin.';
      return;
    }

    const mm = n => (n / 10) + 'mm';
    paper.textContent = '@page { size: ' + mm(paperW) + ' ' + mm(paperH) + '; margin: 0; }';
    preview.classList.toggle('single', single.checked);
    preview.style.setProperty('--paper-w', mm(paperW));
    preview.style.setProperty('--paper-h', mm(paperH));
    preview.style.setProperty('--margin', mm(margin));
    preview.style.setProperty('--badge-w', mm(width));
    preview.style.setProperty('--badge-h', mm(height));
    preview.style.setProperty('--columns', columns);
    const perPage = columns * rows;
    for (let i = 0; i < selected.length; i += perPage) {
      const sheet = document.createElement('div');
      sheet.className = 'badge-sheet';
      sheet.append(...selected.slice(i, i + perPage));
      preview.append(sheet);
    }
    print.disabled = false;
    page = 0;
    showPage(0);
  }

  picker.addEventListener('picklist:change', event => {
    selected = event.detail.values.map(id => tags[id]);
    layout();
  });
  form.addEventListener('input', event => {
    if (event.target.type === 'number' || event.target === single) layout();
  });
  previous.addEventListener('click', () => showPage(page - 1));
  next.addEventListener('click', () => showPage(page + 1));
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!print.disabled) window.print();
  });
  window.addEventListener('resize', () => showPage(page));
  // beforeprint can run while screen CSS still hides the other sheets.
  window.addEventListener('beforeprint', () => {
    preview.classList.add('printing');
    fit(preview);
  });
  window.addEventListener('afterprint', () => preview.classList.remove('printing'));
  layout();
})();

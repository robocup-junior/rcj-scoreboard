// Only the checked badges go to the printer. The preview keeps the rest for reprints.
(() => {
  const form = document.getElementById('badge-settings');
  const sheet = document.querySelector('.badge-sheet');
  const width = document.getElementById('badge-width');
  const height = document.getElementById('badge-height');
  const boxes = [...sheet.querySelectorAll('input')];
  const all = document.getElementById('all-badges');
  const count = document.getElementById('badge-count');
  const print = document.querySelector('button[form="badge-settings"]');

  function updateCount() {
    const n = boxes.filter(box => box.checked).length;
    all.checked = n === boxes.length;
    all.indeterminate = n > 0 && !all.checked;
    print.disabled = !n;
    count.textContent = n + ' of ' + boxes.length + ' selected';
  }

  function fit() {
    // At small sizes or with long names, shrink only the badges that need it.
    let faces = [...sheet.querySelectorAll('.tag-face')];
    faces.forEach(face => face.style.removeProperty('font-size'));
    for (let size = 95; size >= 35; size -= 5) {
      faces = faces.filter(face => face.scrollHeight > face.clientHeight);
      if (!faces.length) break;
      faces.forEach(face => face.style.fontSize = 'min(' + size * .05 + 'cqw, ' + size * .08 + 'cqh)');
    }
  }

  function resize() {
    if (!form.checkValidity()) return;
    sheet.style.setProperty('--badge-w', width.valueAsNumber + 'mm');
    sheet.style.setProperty('--badge-h', height.valueAsNumber + 'mm');
    fit();
  }

  all.addEventListener('change', () => {
    boxes.forEach(box => box.checked = all.checked);
    updateCount();
  });
  sheet.addEventListener('change', updateCount);
  form.addEventListener('input', resize);
  form.addEventListener('submit', event => {
    event.preventDefault();
    if (!print.disabled) window.print();
  });
  window.addEventListener('resize', fit);
  window.addEventListener('beforeprint', fit);
  resize();
  updateCount();
})();

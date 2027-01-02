/* The Export tile set dialog: the options (formats, and for each scale its page count, file name and
   page geometry) are computed by the server (tile_set_pdf.options), so what the dialog says is what the
   download holds. This only picks one and draws its page. */
(() => {
  'use strict';
  const dialog = document.getElementById('tile-export');
  const open = document.querySelector('[data-tile-export-open]');
  if (!dialog || !open) return;
  const options = JSON.parse(document.getElementById('tile-export-options').textContent);
  const count = Number(dialog.dataset.count);
  const $ = (selector) => dialog.querySelector(selector);
  const scale = $('#tile-export-scale');
  const download = $('[data-download]');
  const cm = (mm) => `${+(mm / 10).toFixed(1)}`;

  // a bundled-looking tile: a curve of black line on white
  const tile = (x, y, size) =>
    `<g transform="translate(${x} ${y}) scale(${size / 300})"><rect width="300" height="300" fill="#fff" stroke="#bbb" stroke-width="${300 / size}"/>` +
    '<path d="M150 0 V90 Q150 210 300 150" fill="none" stroke="#111" stroke-width="15"/></g>';

  function pageSvg(v) {
    const [w, h] = v.page;
    let body = '';
    for (let r = 0; r < v.rows; r++) {
      for (let c = 0; c < v.columns; c++) {
        const x = v.origin[0] + c * v.cell[0];
        const y = v.origin[1] + r * v.cell[1];
        body += tile(x, y, v.tile);
        if (v.names) {
          const bar = Math.max(1, Math.min(4, v.tile * 0.05));
          body += `<rect x="${x}" y="${y + v.tile + 2}" width="${v.tile * 0.7}" height="${bar}" fill="#ccc"/>`;
        }
      }
    }
    for (const y of v.cuts) {
      body += `<path d="M0 ${y}h10M${w - 10} ${y}h10" stroke="#111" stroke-width="1.5"/>`;
    }
    if (v.ruler) {
      const [x, y, length] = v.ruler;
      body += `<path d="M${x} ${y}h${length}` + Array.from({ length: 11 }, (_, i) => `M${x + i * 10} ${y}v${i % 5 ? -2.5 : -5}`).join('') + '" stroke="#111" stroke-width="1"/>';
      body += `<text x="${x}" y="${y + 9}" font-size="8" fill="#666">100 mm</text>`;
    }
    return `<svg viewBox="0 0 ${w} ${h}" role="img" aria-label="${gettext('One page of the PDF')}"><defs><clipPath id="tile-export-page"><rect width="${w}" height="${h}"/></clipPath></defs>` +
      `<rect width="${w}" height="${h}" fill="#fff" stroke="#999"/><g clip-path="url(#tile-export-page)">${body}</g></svg>`;
  }

  function sync() {
    const option = options.find((o) => o.key === dialog.querySelector('input[name=tile-export-format]:checked').value);
    $('[data-scale-row]').hidden = !option.scaled;
    const variant = option.variants[option.scaled ? scale.value : '1'];
    const fine = Boolean(variant);
    download.toggleAttribute('aria-disabled', !fine);
    download.classList.toggle('disabled', !fine);
    if (!fine) {
      $('[data-summary]').textContent = gettext('The scale is a whole number from 2 to 30.');
      return;
    }
    $('[data-preview]').innerHTML = pageSvg(variant);
    $('[data-caption]').textContent = interpolate(
      gettext('One page: %(width)s × %(height)s cm'), { width: cm(variant.page[0]), height: cm(variant.page[1]) }, true);
    const pages = interpolate(ngettext('%(count)s page', '%(count)s pages', variant.pages), { count: variant.pages }, true);
    $('[data-summary]').textContent = interpolate(
      ngettext('%(count)s tile shown (filters applied): %(pages)s.', '%(count)s tiles shown (filters applied): %(pages)s.', count),
      { count, pages }, true);
    $('[data-file]').textContent = variant.file;
    const query = `&format=${option.key}` + (option.scaled ? `&scale=${scale.value}` : '');
    download.href = dialog.dataset.pdfUrl + query;
  }

  open.addEventListener('click', () => { sync(); dialog.showModal(); });
  dialog.addEventListener('change', sync);
  scale.addEventListener('input', sync);
  dialog.querySelector('[data-close]').addEventListener('click', () => dialog.close());
  download.addEventListener('click', (event) => {
    if (download.hasAttribute('aria-disabled')) event.preventDefault();
    else setTimeout(() => dialog.close());
  });
})();

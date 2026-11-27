/* "Leagues that play here" on the Fields & rooms edit card and the Add fields page
 * (templates/locations/_leagues.html): the compact drop-down of the calendar's Leagues filter.
 * The button names the picks ("Leagues: SIR, SV"), or what none picked means ("Leagues: every
 * rescue league"); the box closes on a click outside it or Escape.
 */
(() => {
  'use strict';
  /* The button text of one drop-down (a <details data-loc-leagues-drop>). */
  function sync(drop) {
    const summary = drop.querySelector('summary');
    const picked = [...drop.querySelectorAll('input[name="leagues"]:checked')].map((box) => {
      const label = drop.querySelector('label[for="' + box.id + '"]');
      const text = label ? label.textContent.trim() : box.value;
      const abbrev = /\(([^)]+)\)$/.exec(text);
      return abbrev ? abbrev[1] : text;
    });
    summary.textContent = 'Leagues: ' + (!picked.length ? 'every ' + drop.dataset.sport + ' league'
      : picked.length <= 3 ? picked.join(', ') : picked.length + ' picked');
  }
  function wire(root) {
    const drops = [...root.querySelectorAll('[data-loc-leagues-drop]')];
    for (const drop of drops) {
      drop.addEventListener('picklist:change', () => sync(drop));
      drop.addEventListener('change', (e) => { if (e.target.name === 'leagues') sync(drop); });
      sync(drop);
    }
    document.addEventListener('click', (e) => { for (const d of drops) if (d.open && !d.contains(e.target)) d.open = false; });
    document.addEventListener('keydown', (e) => {
      if (e.key !== 'Escape') return;
      for (const d of drops) if (d.open) { d.open = false; d.querySelector('summary').focus(); }
    });
  }
  window.RCJLocLeagues = { sync, wire };
})();

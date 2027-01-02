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
    const text = picked.length > 3 ? gettext('Leagues: %(n)s picked')
      : picked.length ? gettext('Leagues: %(names)s')
        : drop.dataset.sport === 'soccer' ? gettext('Leagues: every soccer league')
          : gettext('Leagues: every rescue league');
    summary.textContent = interpolate(text, { n: picked.length, names: picked.join(', ') }, true);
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
  function setLeagues(fs, ticked) {
    for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) box.checked = ticked.includes(box.value);
    const list = fs.querySelector('[data-picklist]');
    if (list && list.picklist) list.picklist.set(ticked);
    sync(fs.querySelector('[data-loc-leagues-drop]'));
  }

  function setGroup(opts) {
    const { root, typeRow, group, type, picked, writable = true, writableLeagues, typedGroups, onSetLeagues = setLeagues } = opts;
    const typed = typedGroups.includes(group);
    typeRow.hidden = !typed;
    for (const box of root.querySelectorAll('[data-loc-type]')) {
      const mine = box.dataset.locType === group;
      const radios = [...box.querySelectorAll('input[type="radio"]')];
      box.hidden = !mine;
      for (const r of radios) r.disabled = !mine || !writable;
      if (!mine || !radios.length) continue;
      const want = type && radios.some((r) => r.value === type) ? type : radios[0].value;
      for (const r of radios) r.checked = r.value === want;
      const list = box.querySelector('[data-picklist]');
      if (list && list.picklist) list.picklist.refresh();
    }
    for (const fs of root.querySelectorAll('[data-loc-leagues]')) {
      const mine = fs.dataset.locLeagues === group;
      fs.disabled = !mine;
      if (opts.hideLeagues) fs.hidden = !mine;
      if (!mine) continue;
      const allowed = new Set((writableLeagues[group] || []).map(String));
      for (const box of fs.querySelectorAll('input[type="checkbox"][name="leagues"]')) box.disabled = !writable || !allowed.has(box.value);
      onSetLeagues(fs, (picked || []).map(String));
    }
    for (const n of root.querySelectorAll('[data-loc-typed-only]')) n.hidden = !typed;
    for (const n of root.querySelectorAll('[data-loc-soccer-only]')) n.hidden = group !== 'soccer';
  }

  function tickSoccerLeagues(fs, leagueTypes, typeVal, onSetLeagues = setLeagues) {
    const want = Object.entries(leagueTypes).filter(([, t]) => t === typeVal).map(([pk]) => pk);
    onSetLeagues(fs, [...fs.querySelectorAll('input[name="leagues"]')].filter((b) => !b.disabled && want.includes(b.value)).map((b) => b.value));
  }

  window.RCJLocLeagues = { sync, wire, setLeagues, setGroup, tickSoccerLeagues };
})();

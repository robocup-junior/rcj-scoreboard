/* The Type pick lists and "Leagues that play here" (templates/locations/_leagues.html) of the Fields &
 * rooms edit card and the Add fields page. Both follow the location's group: it has a Type list and a
 * leagues drop-down of its own, and only those are shown and sent. The drop-down is the compact one of
 * the calendar's Leagues filter: its button names the picks ("Leagues: SIR, SV"), or what none picked
 * means ("Leagues: every rescue league"); the box closes on a click outside it or Escape.
 *
 * RCJLocLeagues.wire(form, data) returns
 *   setGroup(group, {type, leagues, writable})  show the group's lists with this type (else the first
 *                                               one) and these leagues ticked; writable: false locks them
 *   type()                                      the picked type, "" for a group without types
 *   tickTypeLeagues()                           tick the leagues that play the picked soccer type
 * data: the page's {writableLeagues: {group: [ids]}, leagueTypes: {league id: soccer type}}.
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
  function wire(form, data) {
    const $$ = (s, r = form) => [...r.querySelectorAll(s)];
    const drops = $$('[data-loc-leagues-drop]');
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

    function setLeagues(fs, ticked) {
      for (const box of $$('input[type="checkbox"][name="leagues"]', fs)) box.checked = ticked.includes(box.value);
      const list = fs.querySelector('[data-picklist]');
      if (list && list.picklist) list.picklist.set(ticked);
      sync(fs.querySelector('[data-loc-leagues-drop]'));
    }
    const shownType = () => form.querySelector('[data-loc-type]:not([hidden])');
    const type = () => (shownType() ? rcj.picked(shownType()) : '');

    return {
      type,
      setGroup(group, { type: wanted, leagues, writable = true }) {
        const typed = ['soccer', 'rescue'].includes(group);
        form.querySelector('[data-loc-type-row]').hidden = !typed;
        for (const box of $$('[data-loc-type]')) {
          const mine = box.dataset.locType === group;
          const radios = $$('input[type="radio"]', box);
          box.hidden = !mine;
          for (const r of radios) r.disabled = !mine || !writable;
          if (!mine || !radios.length) continue;
          const want = wanted && radios.some((r) => r.value === wanted) ? wanted : radios[0].value;
          for (const r of radios) r.checked = r.value === want;
          const list = box.querySelector('[data-picklist]');
          if (list && list.picklist) list.picklist.refresh();
        }
        for (const fs of $$('[data-loc-leagues]')) {
          const mine = fs.dataset.locLeagues === group;
          fs.disabled = fs.hidden = !mine; // a disabled fieldset is not sent
          if (!mine) continue;
          const allowed = new Set((data.writableLeagues[group] || []).map(String));
          for (const box of $$('input[type="checkbox"][name="leagues"]', fs)) box.disabled = !writable || !allowed.has(box.value);
          setLeagues(fs, (leagues || []).map(String));
        }
        for (const n of $$('[data-loc-typed-only]')) n.hidden = !typed;
        for (const n of $$('[data-loc-soccer-only]')) n.hidden = group !== 'soccer';
      },
      tickTypeLeagues() { // the type "Other" ticks none
        const fs = form.querySelector('[data-loc-leagues="soccer"]');
        setLeagues(fs, $$('input[name="leagues"]', fs).map((b) => (b.disabled ? null : b.value)).filter((id) => id && data.leagueTypes[id] === type()));
      },
    };
  }
  window.RCJLocLeagues = { wire };
})();

/* The setup wizard bar: asks before Continue / Back / a step pill leaves a page with unsaved
 * changes (S24). Only asks when something actually changed. "Save and continue" posts the
 * page's own form in the background, then makes the move; if the page refuses the save (errors,
 * a confirmation page) the answer replaces the page and the move is not made. */
(function () {
  var bar = document.querySelector('[data-wizard-bar]');
  if (!bar) return;
  // A filter change (tab_swap.js) brings a new bar and runs this again: end the last run's
  // listeners, or they keep the replaced part of the page in memory.
  if (window.rcjWizardRun) window.rcjWizardRun.abort();
  window.rcjWizardRun = new AbortController();
  var signal = window.rcjWizardRun.signal;
  // The bar sticks right under the sticky page heading (its height varies with wrapping).
  function stickUnderHeading() {
    var head = document.querySelector('.main-head');
    var top = head ? head.getBoundingClientRect().bottom - head.getBoundingClientRect().top : 0;
    bar.style.setProperty('--wizard-top', (48 + top) + 'px');
  }
  stickUnderHeading();
  window.addEventListener('resize', stickUnderHeading, { signal: signal });
  var dialog = bar.querySelector('[data-wizard-dialog]');
  var watched = [];
  var pending = null;

  function serialize(form) {
    return new URLSearchParams(new FormData(form)).toString();
  }

  function isEditable(form) {
    if (bar.contains(form) || form.hasAttribute('data-wizard-ignore')) return false;
    if ((form.getAttribute('method') || 'get').toLowerCase() !== 'post') return false;
    return Array.prototype.some.call(form.elements, function (el) {
      var type = (el.type || '').toLowerCase();
      return el.name && ['hidden', 'submit', 'button', 'reset', 'image'].indexOf(type) < 0;
    });
  }

  function snapshot() {
    watched = Array.prototype.filter.call(document.querySelectorAll('form'), isEditable).map(
      function (form) { return { form: form, before: serialize(form) }; }
    );
  }

  document.addEventListener('rcj:form-saved', function (e) {
    watched = watched.filter(function (w) { return w.form.isConnected; });
    var form = e.detail.root;
    if (form.matches('form') && isEditable(form)) watched.push({ form: form, before: serialize(form) });
  }, { signal: signal });

  function dirty() {
    // A form that starts from defaults nothing has saved yet (the leagues ticked for you) counts
    // as changed.
    var changed = watched.filter(function (w) {
      return w.form.hasAttribute('data-wizard-unsaved') || serialize(w.form) !== w.before;
    });
    document.querySelectorAll('[data-wizard-editor]').forEach(function (root) {
      // Save API edits before a form can replace the document with a confirmation page.
      if (root.wizardEditor && root.wizardEditor.dirty()) changed.unshift({ editor: root.wizardEditor });
    });
    return changed;
  }

  // A page written in after a refused save runs this script when 'load' has already fired:
  // take the snapshot at once then, or a second Continue would skip the dialog (V5-28).
  if (document.readyState === 'complete') {
    setTimeout(snapshot, 0);
  } else {
    window.addEventListener('load', function () { setTimeout(snapshot, 0); }, { signal: signal });
  }

  // Save every changed form of the page in turn, then make the move (V5-20). A refused save
  // stops the chain and shows why.
  function saveAllThen(entries, move) {
    if (!entries.length) { move.submit(); return; }
    saveThen(entries[0], move, function () { saveAllThen(entries.slice(1), move); });
  }

  function saveThen(entry, move, next) {
    if (entry.editor) {
      entry.editor.save().then(function (saved) { if (saved) next(); }).catch(function () {});
      return;
    }
    var form = entry.form;
    fetch(form.getAttribute('action') || window.location.href, {
      method: 'POST',
      body: new FormData(form),
      credentials: 'same-origin',
      headers: { 'X-Requested-With': 'wizard' }
    }).then(function (response) {
      // The server answers a background save with a verdict (core.setup.middleware): saved,
      // or refused with the page to open to see why (an error, a login after a timeout).
      var saved = response.headers.get('X-Wizard-Saved');
      if (saved === '1') {
        var moveUrl = response.headers.get('X-Wizard-Move');
        if (moveUrl) move.action = moveUrl;
        var destination = response.headers.get('X-Wizard-Location');
        var returnTo = move.querySelector('input[name="next"]');
        if (destination && returnTo) returnTo.value = destination;
        next();
        return null;
      }
      var where = response.headers.get('X-Wizard-Location');
      if (saved === '0' && where) {
        window.location.assign(where);
        return null;
      }
      return response.text().then(function (html) {
        document.open();
        document.write(html);
        document.close();
      });
    }).catch(function () { /* offline: stay on the page, the edits are still in it */ });
  }

  bar.addEventListener('submit', function (event) {
    var move = event.target;
    if (!move.hasAttribute('data-wizard-guard')) return;
    var changed = dirty();
    if (!changed.length || !dialog || typeof dialog.showModal !== 'function') return;
    event.preventDefault();
    pending = { entries: changed, move: move };
    // The button names what will happen: Save and continue / go back / close (V5-21).
    var label = move.getAttribute('data-wizard-label');
    var saveButton = dialog.querySelector('[data-wizard-save]');
    if (saveButton && label) saveButton.textContent = label;
    dialog.showModal();
  });

  if (dialog) {
    var save = dialog.querySelector('[data-wizard-save]');
    var stay = dialog.querySelector('[data-wizard-stay]');
    if (save) save.addEventListener('click', function () {
      var p = pending;
      dialog.close();
      // Skip asks too: once the page is saved the step is not skipped, it is done.
      if (p && p.move.hasAttribute('data-wizard-skip')) {
        var action = p.move.querySelector('input[name="action"]');
        if (action) action.value = 'continue';
      }
      if (p) saveAllThen(p.entries, p.move);
    });
    if (stay) stay.addEventListener('click', function () { pending = null; dialog.close(); });
    dialog.addEventListener('cancel', function () { pending = null; });
  }
})();

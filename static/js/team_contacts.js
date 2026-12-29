(() => {
  const add = document.getElementById('add-contact');
  const contacts = document.getElementById('team-contacts');
  const total = document.getElementById('id_contacts-TOTAL_FORMS');
  const feedback = document.getElementById('contact-feedback');
  const countLabel = document.getElementById('contact-count');
  if (!add || !contacts || !total) return;
  document.getElementById('contact-fallback').hidden = true;

  const serverErrors = new WeakMap();
  const highlightDuplicates = () => {
    if (!document.querySelector('.team-error-summary')) return;
    const addresses = new Map();
    contacts.querySelectorAll('[data-contact-row]').forEach(row => {
      const input = row.querySelector('[name$="-email"]');
      const errorId = `${input.id}_duplicate`;
      const oldError = document.getElementById(errorId);
      if (oldError) oldError.remove();
      input.removeAttribute('aria-describedby');
      input.removeAttribute('aria-invalid');
      const original = serverErrors.get(input);
      if (original.invalid) input.setAttribute('aria-invalid', original.invalid);
      if (original.description) input.setAttribute('aria-describedby', original.description);
      const email = input.value.trim().toLowerCase();
      if (!email || row.querySelector('[name$="-DELETE"]').checked) return;
      if (!addresses.has(email)) addresses.set(email, []);
      addresses.get(email).push(input);
    });
    addresses.forEach(inputs => {
      if (inputs.length < 2) return;
      inputs.forEach(input => {
        const error = document.createElement('span');
        error.id = `${input.id}_duplicate`;
        error.className = 'team-field-error';
        error.textContent = gettext('This email address appears more than once.');
        input.after(error);
        input.setAttribute('aria-invalid', 'true');
        input.setAttribute('aria-describedby', [serverErrors.get(input).description, error.id].filter(Boolean).join(' '));
      });
    });
  };
  const updateCount = () => {
    const active = [...contacts.querySelectorAll('[data-contact-row]')].filter(row =>
      !row.querySelector('[name$="-DELETE"]').checked &&
      row.querySelector('[name$="-email"]').value.trim(),
    ).length;
    const countText = interpolate(ngettext('%(count)s contact', '%(count)s contacts', active), {count: active}, true);
    if (countLabel.textContent !== countText) countLabel.textContent = countText;
    highlightDuplicates();
    add.disabled = Number(total.value) >= 100 && !contacts.querySelector('[data-contact-row][hidden]');
    if (add.disabled) feedback.textContent = gettext('The contact limit is 100. Remove a contact and save before adding more.');
  };
  const prepare = row => {
    const checkbox = row.querySelector('[name$="-DELETE"]');
    const fields = row.querySelectorAll('.team-contact-fields, .team-contact-messaging');
    const removed = row.querySelector('[data-contact-removed]');
    const removeButton = row.querySelector('[data-remove-contact]');
    const undo = row.querySelector('[data-undo-contact]');
    const email = row.querySelector('[name$="-email"]');
    if (!serverErrors.has(email)) serverErrors.set(email, {invalid: email.getAttribute('aria-invalid'), description: email.getAttribute('aria-describedby')});
    const name = row.querySelector('[name$="-name"]');
    row.querySelector('.team-contact-native-delete').hidden = true;
    removeButton.hidden = false;
    const sync = () => {
      fields.forEach(part => { part.hidden = checkbox.checked; });
      removed.hidden = !checkbox.checked;
      row.classList.toggle('is-removed', checkbox.checked);
      row.querySelector('[data-removed-contact-name]').textContent = email.value.trim() || name.value.trim() || gettext('New contact');
      const badge = row.querySelector('[data-contact-new]');
      if (badge) badge.hidden = checkbox.checked;
      updateCount();
    };
    removeButton.addEventListener('click', () => {
      checkbox.checked = true;
      sync();
      feedback.textContent = gettext('Contact marked for removal. Save to apply, or choose Undo.');
      undo.focus();
    });
    undo.addEventListener('click', () => {
      checkbox.checked = false;
      sync();
      feedback.textContent = gettext('Contact removal undone.');
      removeButton.focus();
    });
    row.addEventListener('input', updateCount);
    // A different person is a new consent: editing the name or email of a saved contact
    // unticks consent and keep once, so an old tick cannot carry over by accident. The host
    // can tick them again for the new person in the same save.
    const consent = row.querySelector('[name$="-consent"]');
    const keep = row.querySelector('[name$="-keep_after_archive"]');
    const people = [name, email];
    const saved = people.map(field => field.defaultValue);
    // A new row has no saved person yet: its first keystrokes must not undo ticks the host made.
    const id = row.querySelector('[name$="-id"]');
    const isSaved = !!(id && id.value);
    let reset = !isSaved;
    people.forEach(field => field.addEventListener('input', () => {
      if (reset || !people.some((f, i) => f.value.trim().toLowerCase() !== saved[i].trim().toLowerCase())) return;
      reset = true;
      if (consent) consent.checked = false;
      if (keep) keep.checked = false;
    }));
    sync();
  };
  contacts.querySelectorAll('[data-contact-row]').forEach(row => {
    const input = row.querySelector('[name$="-email"]');
    serverErrors.set(input, {invalid: input.getAttribute('aria-invalid'), description: input.getAttribute('aria-describedby')});
  });
  contacts.querySelectorAll('[data-contact-row]').forEach(row => {
    prepare(row);
    if (row.querySelector('[data-contact-new]') &&
        !row.querySelector('[name$="-email"]').value &&
        !row.querySelector('[name$="-name"]').value &&
        !row.querySelector('.team-field-error') &&
        !row.querySelector('[name$="-DELETE"]').checked) row.hidden = true;
  });
  updateCount();
  add.hidden = false;
  add.addEventListener('click', () => {
    const spare = contacts.querySelector('[data-contact-row][hidden]');
    if (spare) {
      spare.hidden = false;
      updateCount();
      spare.querySelector('[name$="-email"]').focus();
      feedback.textContent = gettext('New contact added. Enter an email address and save.');
      return;
    }
    const index = Number(total.value);
    if (index >= 100) return;
    const template = document.getElementById('empty-contact');
    contacts.insertAdjacentHTML('beforeend', template.innerHTML.replaceAll('__prefix__', String(index)));
    total.value = index + 1;
    const row = contacts.lastElementChild;
    prepare(row);
    if (window.RCJPickList) window.RCJPickList.init(row); // the new row's Role pick list
    row.querySelector('[name$="-email"]').focus();
    feedback.textContent = gettext('New contact added. Enter an email address and save.');
  });
})();

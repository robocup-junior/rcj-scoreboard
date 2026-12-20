// Keep the pick list's own search within the managers who can take this enquiry.
// EnquiryUpdateForm checks the same choices on submission, with or without this script.
document.addEventListener('DOMContentLoaded', () => {
  const data = document.getElementById('assignee-scopes');
  const scopes = JSON.parse(data.textContent);
  const form = data.closest('form');
  const list = form.querySelector('#id_assignee');
  const scroll = list.querySelector('[data-pl-scroll]');
  const rows = [...scroll.querySelectorAll('[data-pl-row]')];

  function refresh(initial) {
    const sport = form.elements.category.value === 'league' ? form.elements.sport.value : '';
    const choices = rows.filter(row => {
      const input = row.querySelector('input');
      // A saved assignee who lost the role can stay until the category or league changes.
      if (initial && input.checked) return true;
      if (!input.value || scopes[input.value].includes(sport)) return true;
      input.checked = false;
      return false;
    });
    scroll.replaceChildren(...choices);
    if (!scroll.querySelector('input:checked')) scroll.querySelector('input[value=""]').checked = true;
    list.picklist.refresh();
  }

  form.addEventListener('picklist:change', event => {
    if (['category', 'sport'].includes(event.detail.name)) refresh(false);
  });
  refresh(true);
});

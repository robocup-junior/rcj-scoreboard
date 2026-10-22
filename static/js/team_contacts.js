(() => {
  const add = document.getElementById('add-contact');
  if (!add) return;
  add.addEventListener('click', () => {
    const total = document.getElementById('id_contacts-TOTAL_FORMS');
    const count = Number(total.value);
    if (count >= 100) return;
    const template = document.getElementById('empty-contact');
    document.getElementById('team-contacts').insertAdjacentHTML(
      'beforeend', template.innerHTML.replaceAll('__prefix__', String(count)),
    );
    total.value = count + 1;
  });
})();

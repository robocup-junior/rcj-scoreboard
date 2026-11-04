// Filter-as-you-type for the referee form's conflict checkboxes: #referee-conflict-search
// hides the [data-conflict-list] options whose team, school or league text lacks the query.
// Hidden boxes still submit, so the saved conflicts do not change.
(() => {
  const input = document.getElementById("referee-conflict-search");
  const list = document.querySelector("[data-conflict-list]");
  if (!input || !list) return;
  const count = document.getElementById("referee-conflict-count");
  const options = [...list.querySelectorAll(".form-check")];
  const groups = [...list.querySelectorAll(":scope > div > .mb-2")];
  const text = (el) => el.textContent.replace(/\s+/g, " ").trim().toLowerCase();
  const haystacks = new Map(options.map((el) => [el, text(el)]));
  const groupText = new Map(groups.map((group) => [group, text(group.querySelector(".form-label") || group)]));

  const apply = () => {
    const query = input.value.trim().toLowerCase();
    let visible = 0;
    for (const group of groups) {
      const groupMatch = query !== "" && groupText.get(group).includes(query);
      let shown = 0;
      for (const option of group.querySelectorAll(".form-check")) {
        const match = query === "" || groupMatch || haystacks.get(option).includes(query);
        option.hidden = !match;
        if (match) shown += 1;
      }
      group.hidden = shown === 0;
      visible += shown;
    }
    count.hidden = query === "";
    count.textContent = query === "" ? "" : `${visible} of ${options.length} shown`;
  };

  input.addEventListener("input", apply);
  apply();
})();

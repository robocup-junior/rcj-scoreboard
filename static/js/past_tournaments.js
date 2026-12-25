// "RoboCup tournaments you have been to" (templates/widgets/past_tournaments.html): the search
// box, and the button that moves a tournament that is not on the list into the list.
(() => {
  const fold = (text) => text.normalize("NFD").replace(/\p{M}/gu, "").toLowerCase();

  function setUp(box) {
    const search = box.querySelector("[data-past-search]");
    const list = box.querySelector("[data-past-list]");
    const none = box.querySelector("[data-past-none]");
    const own = box.querySelector("[data-past-own]");
    const [name, year, role] = own.querySelectorAll("input, select");
    for (const el of box.querySelectorAll("[data-past-js]")) el.hidden = false;

    function filter() {
      const words = fold(search.value).split(/\s+/).filter(Boolean);
      let shown = 0;
      for (const group of list.querySelectorAll("[data-past-year]")) {
        let inGroup = 0;
        for (const row of group.querySelectorAll("[data-past-row]")) {
          const text = fold(`${row.querySelector("[data-past-label]").textContent} ${group.dataset.pastYear}`);
          row.hidden = !words.every((word) => text.includes(word));
          if (!row.hidden) inGroup += 1;
        }
        group.hidden = !inGroup;
        shown += inGroup;
      }
      none.hidden = shown > 0;
      list.hidden = !shown;
    }

    function groupOf(value) {
      const groups = [...list.querySelectorAll("[data-past-year]")];
      const found = groups.find((group) => group.dataset.pastYear === value);
      if (found) return found;
      const group = document.createElement("div");
      group.dataset.pastYear = value;
      const head = document.createElement("div");
      head.className = "past-year";
      head.textContent = value;
      group.append(head);
      list.insertBefore(group, groups.find((other) => Number(other.dataset.pastYear) < Number(value)) || null);
      return group;
    }

    function rowFor(title, value) {
      const group = groupOf(value);
      const text = title.includes(value) ? title : `${title} (${value})`;
      const rows = [...group.querySelectorAll("[data-past-row]")];
      const same = rows.find((row) => fold(row.querySelector("[data-past-label]").textContent) === fold(text));
      if (same) return same;
      const row = document.createElement("div");
      row.className = "past-row";
      row.dataset.pastRow = "";
      const label = document.createElement("span");
      label.id = `${name.id}_${value}_own${list.querySelectorAll("[data-past-row]").length}`;
      label.dataset.pastLabel = "";
      label.textContent = text;
      const select = list.querySelector("select")?.cloneNode(true) || role.cloneNode(true);
      if (select.options[0].value !== "") select.prepend(new Option(box.dataset.pastOff, ""));
      select.className = "form-select form-select-sm";
      select.name = name.name.replace(/_name$/, "");
      select.removeAttribute("id");
      select.setAttribute("aria-labelledby", label.id);
      for (const option of select.options) {
        if (option.value) option.value = `${option.value.split("|")[0]}|${value}|${title}`;
      }
      row.append(label, select);
      group.append(row);
      return row;
    }

    function add() {
      const title = name.value.trim().replace(/\s+/g, " ");
      name.required = year.required = true;
      const valid = name.reportValidity() && year.reportValidity();
      name.required = year.required = false;
      if (!valid) return;
      const row = rowFor(title, String(Number(year.value)));
      const select = row.querySelector("select");
      select.selectedIndex = [...select.options].findIndex((option) => option.value.startsWith(`${role.value}|`));
      name.value = year.value = search.value = "";
      filter();
      row.scrollIntoView({ block: "nearest" });
      select.focus();
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }

    search.addEventListener("input", (event) => {
      event.stopPropagation(); // the search is no part of the answer
      filter();
    });
    search.addEventListener("keydown", (event) => {
      if (event.key === "Enter") event.preventDefault();
    });
    own.addEventListener("keydown", (event) => {
      if (event.key === "Enter" && event.target.matches("input")) {
        event.preventDefault();
        add();
      }
    });
    own.querySelector("[data-past-add]").addEventListener("click", add);
  }

  document.querySelectorAll("[data-past-tournaments]").forEach(setUp);
})();

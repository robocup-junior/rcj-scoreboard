// Searchable combobox for the "attach an existing module" picker: for each
// <form data-module-combobox>, hide the required <select name="module_pk">
// (still the submitted control) and drive it from a text input + listbox.
(function () {
  "use strict";

  document.querySelectorAll("form[data-module-combobox]").forEach(setup);

  function setAttributes(el, attrs) {
    Object.keys(attrs).forEach(function (name) { el.setAttribute(name, attrs[name]); });
  }

  function setup(form, formIndex) {
    var select = form.querySelector('select[name="module_pk"]');
    if (!select) return;

    var items = Array.from(select.options)
      .filter(function (opt) { return opt.value; })
      .map(function (opt) {
        return {
          value: opt.value,
          label: opt.textContent.trim(),
          search: (opt.getAttribute("data-search") || opt.textContent).toLowerCase(),
        };
      });
    if (items.length === 0) return;

    // A display:none required control is not focusable, so the browser would
    // block submit silently; "must pick one" is enforced in the submit handler.
    select.style.display = "none";
    select.required = false;
    select.setAttribute("aria-hidden", "true");
    select.tabIndex = -1;

    var listId = "module-combobox-list-" + formIndex;

    var wrap = document.createElement("div");
    wrap.className = "module-combobox";

    var input = document.createElement("input");
    input.className = "form-control";
    setAttributes(input, {
      type: "text",
      autocomplete: "off",
      placeholder: "Search MAC, label, or type…",
      role: "combobox",
      "aria-expanded": "false",
      "aria-autocomplete": "list",
      "aria-controls": listId,
      "aria-label": "Search unassigned modules",
    });

    var list = document.createElement("ul");
    list.className = "module-combobox-list";
    list.id = listId;
    list.setAttribute("role", "listbox");
    list.hidden = true;

    wrap.append(input, list);
    select.parentNode.insertBefore(wrap, select);

    var filtered = [];
    var activeIndex = -1;

    function open() {
      list.hidden = false;
      input.setAttribute("aria-expanded", "true");
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
    }

    function updateActive() {
      list.querySelectorAll(".module-combobox-option").forEach(function (el, i) {
        var on = i === activeIndex;
        el.classList.toggle("is-active", on);
        el.setAttribute("aria-selected", on ? "true" : "false");
        if (on) {
          input.setAttribute("aria-activedescendant", el.id);
          el.scrollIntoView({ block: "nearest" });
        }
      });
    }

    function render() {
      var query = input.value.trim().toLowerCase();
      filtered = items.filter(function (it) {
        return query === "" || it.search.indexOf(query) !== -1;
      });

      list.textContent = "";
      if (filtered.length === 0) {
        var none = document.createElement("li");
        none.className = "module-combobox-empty muted";
        none.textContent = "No modules match.";
        list.appendChild(none);
      } else {
        filtered.forEach(function (it, i) {
          var li = document.createElement("li");
          li.className = "module-combobox-option";
          li.id = listId + "-opt-" + i;
          setAttributes(li, { role: "option", "aria-selected": "false" });
          li.textContent = it.label;
          li.dataset.value = it.value;
          // mousedown, not click: the choice must register before blur closes the list.
          li.addEventListener("mousedown", function (e) {
            e.preventDefault();
            choose(it);
          });
          list.appendChild(li);
        });
      }
      activeIndex = -1;
      updateActive();
    }

    function choose(it) {
      select.value = it.value;
      input.value = it.label;
      input.removeAttribute("aria-invalid");
      close();
    }

    input.addEventListener("focus", function () {
      render();
      open();
    });
    input.addEventListener("input", function () {
      if (select.value) select.value = ""; // any edit invalidates a prior pick
      render();
      open();
    });
    input.addEventListener("keydown", function (e) {
      if (e.key === "ArrowDown") {
        e.preventDefault();
        open();
        if (activeIndex < filtered.length - 1) {
          activeIndex += 1;
          updateActive();
        }
      } else if (e.key === "ArrowUp") {
        e.preventDefault();
        if (activeIndex > 0) {
          activeIndex -= 1;
          updateActive();
        }
      } else if (e.key === "Enter") {
        if (!list.hidden && activeIndex >= 0 && activeIndex < filtered.length) {
          e.preventDefault();
          choose(filtered[activeIndex]);
        }
      } else if (e.key === "Escape") {
        close();
      }
    });

    document.addEventListener("click", function (e) { if (!wrap.contains(e.target)) close(); });

    form.addEventListener("submit", function (e) {
      if (!select.value) {
        e.preventDefault();
        input.setAttribute("aria-invalid", "true");
        open();
        render();
        input.focus();
      }
    });
  }
})();

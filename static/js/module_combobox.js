// Progressive-enhancement searchable combobox for the "attach an existing
// module" picker on the robot inspection page. Targets any
// <form data-module-combobox> that wraps a required <select name="module_pk">.
// It hides the native select (which stays the submitted control) and builds
// a text input + filtered listbox: type part of a MAC / label / type, pick a
// result, then Assign. With JS off the plain <select> is shown and works as
// before, so the server flow (POST module_pk -> RobotModuleAttachView, which
// re-validates the pk) is untouched either way.
(function () {
  "use strict";

  var forms = document.querySelectorAll("form[data-module-combobox]");
  Array.prototype.forEach.call(forms, function (form, formIndex) {
    setup(form, formIndex);
  });

  function setup(form, formIndex) {
    var select = form.querySelector('select[name="module_pk"]');
    if (!select) {
      return;
    }

    // Build the searchable item list from the real <option>s, skipping the
    // empty placeholder. data-search carries MAC + label + type; the visible
    // text mirrors the option label (MAC · label).
    var items = Array.prototype.slice
      .call(select.options)
      .filter(function (opt) {
        return opt.value;
      })
      .map(function (opt) {
        return {
          value: opt.value,
          label: opt.textContent.trim(),
          search: (opt.getAttribute("data-search") || opt.textContent).toLowerCase(),
        };
      });
    if (items.length === 0) {
      return;
    }

    // Hide the native select but keep it in the form as the submitted
    // control. Drop `required` from it: a display:none required control is
    // not focusable, so the browser would block submit with a console error
    // instead of showing UI. We enforce "must pick one" in the submit
    // handler below instead.
    select.style.display = "none";
    select.required = false;
    select.setAttribute("aria-hidden", "true");
    select.tabIndex = -1;

    var listId = "module-combobox-list-" + formIndex;

    var wrap = document.createElement("div");
    wrap.className = "module-combobox";

    var input = document.createElement("input");
    input.type = "text";
    input.className = "form-control";
    input.autocomplete = "off";
    input.placeholder = "Search MAC, label, or type…";
    input.setAttribute("role", "combobox");
    input.setAttribute("aria-expanded", "false");
    input.setAttribute("aria-autocomplete", "list");
    input.setAttribute("aria-controls", listId);
    input.setAttribute("aria-label", "Search unassigned modules");

    var list = document.createElement("ul");
    list.className = "module-combobox-list";
    list.id = listId;
    list.setAttribute("role", "listbox");
    list.hidden = true;

    wrap.appendChild(input);
    wrap.appendChild(list);
    select.parentNode.insertBefore(wrap, select);

    var filtered = [];
    var activeIndex = -1;

    function open() {
      if (list.hidden) {
        list.hidden = false;
        input.setAttribute("aria-expanded", "true");
      }
    }

    function close() {
      list.hidden = true;
      input.setAttribute("aria-expanded", "false");
      activeIndex = -1;
      input.removeAttribute("aria-activedescendant");
    }

    function updateActive() {
      var opts = list.querySelectorAll(".module-combobox-option");
      Array.prototype.forEach.call(opts, function (el, i) {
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
          li.setAttribute("role", "option");
          li.setAttribute("aria-selected", "false");
          li.textContent = it.label;
          li.dataset.value = it.value;
          // mousedown (not click) so the choice registers before the input's
          // blur closes the list.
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

    // Any edit invalidates a prior pick, so the user can't Assign a stale
    // selection that no longer matches what's typed.
    function clearSelection() {
      if (select.value) {
        select.value = "";
      }
    }

    input.addEventListener("focus", function () {
      render();
      open();
    });
    input.addEventListener("input", function () {
      clearSelection();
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

    document.addEventListener("click", function (e) {
      if (!wrap.contains(e.target)) {
        close();
      }
    });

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

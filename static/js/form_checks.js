// Checks a form before it posts and says what is wrong at the field (the server keeps checking the
// same: without the script the post goes through and comes back with the error summary).
//
//   <form data-checks> ... marks a form; its rules sit on elements inside it:
//   data-check="picked"   a wrapper (a pick list): at least one box or radio named
//                         data-check-name is ticked (a control outside the form with form="id" counts)
//   data-check="filled"   an input: not empty
//   data-check="min"      an input: a whole number of at least data-check-min (and at most
//                         data-check-max when set; empty passes unless data-check-required is set)
//   data-check-message    the text shown under the element (a div.invalid-feedback, role="alert")
//   data-check-for        "a b": the rule applies only to the submit button whose value is a or b
//   data-check-dim        on a submit button: aria-disabled (dimmed, still clickable) while one of the rules
//                         that apply to it fails; a click then shows why
//   Rules inside a hidden element are skipped. The first failing field gets the focus.
//
// The check runs on the click of the submit button, before any confirmation question
// (confirm_forms.js), so nothing is asked about a post that cannot go through.
(function () {
  "use strict";

  // A ticked checkbox with a value, or any ticked radio (the "none" row, value "", is a pick).
  function ticked(form, name) {
    return Array.prototype.some.call(form.elements, function (el) {
      return el.name === name && el.checked && (el.type === "radio" || (el.type === "checkbox" && el.value !== ""));
    });
  }

  // The rules of a form: elements inside it, and controls that name it with form="id" (a row's
  // input beside its own Save button).
  function rulesOf(form) {
    var found = new Set(form.querySelectorAll("[data-check]"));
    Array.prototype.forEach.call(form.elements, function (el) {
      if (el.hasAttribute("data-check")) found.add(el);
    });
    return Array.from(found);
  }

  function problem(form, rule) {
    var kind = rule.getAttribute("data-check");
    if (kind === "picked") return !ticked(form, rule.getAttribute("data-check-name"));
    var value = (rule.value || "").trim();
    if (kind === "filled") return value === "";
    if (kind === "min") {
      if (value === "") return rule.hasAttribute("data-check-required");
      var most = rule.getAttribute("data-check-max");
      return !/^-?\d+$/.test(value) || parseInt(value, 10) < parseInt(rule.getAttribute("data-check-min"), 10)
        || (most !== null && parseInt(value, 10) > parseInt(most, 10));
    }
    return false;
  }

  function messageOf(rule) {
    var next = rule.nextElementSibling;
    return next && next.hasAttribute("data-check-error") ? next : null;
  }

  function clear(rule) {
    var box = messageOf(rule);
    if (box) box.remove();
    rule.removeAttribute("aria-invalid");
  }

  function show(rule) {
    clear(rule);
    var box = document.createElement("div");
    box.className = "invalid-feedback d-block";
    box.setAttribute("role", "alert");
    box.setAttribute("data-check-error", "");
    box.textContent = rule.getAttribute("data-check-message") || gettext("Check this.");
    rule.insertAdjacentElement("afterend", box);
    rule.setAttribute("aria-invalid", "true");
  }

  function focusIn(rule) {
    var target = rule.matches("input, select, textarea, button") ? rule
      : rule.querySelector("[data-pl-pop-btn], input:not([type=hidden]), button");
    if (target && target.focus) target.focus();
  }

  document.addEventListener("click", function (event) {
    var button = event.target.closest && event.target.closest('button[type="submit"], input[type="submit"]');
    var form = button && (button.form || button.closest("form"));
    if (!form || !form.hasAttribute("data-checks")) return;
    var action = button.value;
    var failed = [];
    rulesOf(form).forEach(function (rule) {
      clear(rule);
      if (rule.closest("[hidden]")) return;
      var only = rule.getAttribute("data-check-for");
      if (only && only.split(" ").indexOf(action) < 0) return;
      if (problem(form, rule)) failed.push(rule);
    });
    if (!failed.length) return;
    event.preventDefault();
    event.stopPropagation();
    failed.forEach(show);
    focusIn(failed[0]);
  }, true);

  // data-check-dim on a submit button: aria-disabled while one of its rules fails. It stays focusable
  // and clickable, so a click still shows why (a disabled button would hide the message). Rules in
  // hidden elements count: the bulk bar itself is hidden until a row is ticked.
  function dim(form) {
    form.querySelectorAll("[data-check-dim]").forEach(function (button) {
      var failing = rulesOf(form).some(function (rule) {
        var only = rule.getAttribute("data-check-for");
        return (!only || only.split(" ").indexOf(button.value) >= 0) && problem(form, rule);
      });
      button.setAttribute("aria-disabled", failing ? "true" : "false");
    });
  }

  function dimAll() {
    document.querySelectorAll("form[data-checks]").forEach(dim);
  }

  document.addEventListener("picklist:change", function (event) {
    var form = event.target.closest && event.target.closest("form[data-checks]");
    if (form) dim(form);
  });
  document.addEventListener("content:swapped", dimAll);
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", dimAll);
  else dimAll();

  // A fixed field clears its message at once.
  document.addEventListener("change", function (event) {
    var form = event.target.closest && event.target.closest("form[data-checks]");
    if (!form) return;
    rulesOf(form).forEach(function (rule) {
      if (messageOf(rule) && !problem(form, rule)) clear(rule);
    });
    dim(form);
  });
  document.addEventListener("input", function (event) {
    var rule = event.target.closest && event.target.closest("[data-check]");
    if (rule && messageOf(rule) && !problem(rule.closest("form"), rule)) clear(rule);
  });
})();

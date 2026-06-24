# Inspection: live MAC-address formatting as you type

**Date:** 2026-06-19
**Issue:** #66 (modules: automatically add ":" after two characters)

## Problem

Registering an inspection module means typing a MAC address into a text
field. Today the scrutineer types the colons by hand (or relies on the
save-time normaliser). #66 asks that the `:` separators appear automatically as
the address is entered, so the field reads `A1:B2:C3:D4:E5:F6` while typing.

## Background

Two inputs accept a MAC, both named `mac_address`:

- the hand-written "Register for this robot" form in
  `templates/soccer/inspection/robot.html`, and
- the Django-rendered module edit form in
  `templates/soccer/inspection/module_edit.html` (`{{ form }}`).

`soccer.inspection.normalize_mac` already accepts colon/dash/dot/space/no
separators and uppercases on save, so the backend is forgiving. This change is
purely a typing-UX enhancement with no validation, model, or view impact.

The app loads small vanilla-JS files from `static/js/` with
`{% static %}` + `defer` (e.g. `reorder.js`, `match_stepper.js`). There is no
JS test runner in the repo.

## Design

A new static file `static/js/mac_input.js` (vanilla JS, no dependencies). On
`DOMContentLoaded` it selects every `input[name="mac_address"]` and attaches an
`input`-event handler that reformats the value:

1. Strip non-hex characters, uppercase, and cap at 12 hex digits.
2. Regroup into pairs joined by `:` (`A1:B2:C3:D4:E5:F6`).
3. Preserve the caret across the reformat by counting the hex digits before the
   cursor and repositioning after the same number of hex digits in the
   reformatted string; when the cursor lands immediately after a completed pair,
   skip past the inserted colon so the next digit opens the next group.

It also formats once on init, which is idempotent for the already-normalised
edit-form value.

Wiring: add `<script src="{% static 'js/mac_input.js' %}" defer></script>` to
`robot.html` and `module_edit.html`; the single `name="mac_address"` selector
covers both. Add `maxlength="17"` to the hand-written input as a no-JS backstop.

### Behaviour decisions

- **Smart formatting** (chosen over colons-only): non-hex keystrokes are
  ignored, input is uppercased live, and the value is capped at 6 pairs. Pasting
  `a1b2c3d4e5f6`, `A1-B2-C3-...`, or already-colon-separated forms all reformat
  correctly because the handler rebuilds from the stripped hex digits on every
  `input` event.
- **Progressive enhancement:** with JS disabled the field behaves exactly as
  today — `normalize_mac` fixes whatever is submitted on save.

## Testing

No JS test runner exists, and adding one for a ~30-line script is
disproportionate. Verification is browser-based (chrome-cdp on the local dev
server) against the `robot.html` register form: typing, paste (dashed /
lowercase / no-separator), non-hex rejection, backspace over a colon, and
mid-string caret position. The existing `normalize_mac` Python tests are
unchanged and continue to cover the save path.

## Out of scope

- No backend, model, form, or `normalize_mac` changes.
- No new JS dependency or build step.

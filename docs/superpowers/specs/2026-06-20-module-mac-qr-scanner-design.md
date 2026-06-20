# Module MAC QR scanner — design

GitHub issue: [#67](https://github.com/robocup-junior/rcj-scoreboard/issues/67) —
"modules: add Mac qr scanner".

## Problem

Registering a soccer communication module requires typing its MAC address
(`AA:BB:CC:DD:EE:FF`). During inspection a scorekeeper does this on a phone or
tablet, many times in a row, and a single mistyped hex digit silently
registers the wrong module. Each module already shows a QR code of its own MAC
on its OLED, so we can scan instead of type.

## What the QR encodes (verified against firmware)

The module firmware
([robocup-junior/soccer-communication-module](https://github.com/robocup-junior/soccer-communication-module))
renders the QR on its "wait for connection" screen from `mac_string`:

```cpp
// functions.cpp
sprintf(BLE_mac, "%02X:%02X:%02X:%02X:%02X:%02X", base_mac[0], ...);
// display.cpp
qrcode.create(mac_string);   // mac_string == BLE_MAC_to_string()
```

So the **entire QR payload is the MAC in uppercase, colon-separated form**,
e.g. `A1:B2:C3:D4:E5:F6`. This is exactly what the server already expects:
`soccer.inspection.MAC_PATTERN` (`^([0-9A-F]{2}:){5}[0-9A-F]{2}$`) and
`normalize_mac()`. A scan therefore needs **no extraction or transformation** —
the decoded text is dropped straight into the existing MAC input.

("Mac" in the issue title means *MAC address*. The scanning device is the
scorekeeper's phone/tablet/laptop, not necessarily an Apple Mac.)

## Principles

- **Progressive enhancement.** The scanner only ever *fills an existing text
  input*. With no JS, no camera, or an insecure context, the forms behave
  exactly as today (manual typing). No new server-side code path.
- **Server stays the source of truth.** All validation, duplicate-MAC checks,
  and normalization remain in `ModuleForm` / `RobotModuleRegisterView` /
  `Module.save()`. The client-side normalization is a convenience mirror, not a
  new authority.
- **No new dependencies on the network at runtime.** The decode library is
  vendored locally so a flaky tournament venue network cannot break scanning.

## Architecture

Entirely client-side, two new static files plus small template/form tweaks.

### New static files

- `static/js/jsqr.min.js` — vendored [jsQR](https://github.com/cozmo/jsQR)
  (MIT, pure JS, ~130 KB minified with terser since upstream ships no minified
  dist). Chosen over the native `BarcodeDetector` API because
  `BarcodeDetector` is absent on iOS Safari (common at RCJ events); jsQR works
  everywhere via `getUserMedia` + `<canvas>`. Vendored (not CDN) so it keeps
  working without internet, unlike the existing CDN `bootstrap`/`sortablejs`.
- `static/js/mac_scanner.js` — the scanner component, vanilla JS matching the
  repo's existing plain-JS style (`reorder.js`, `match_stepper.js`).

### `mac_scanner.js` behaviour

1. On `DOMContentLoaded`, select every `input[data-mac-scan]`.
2. **Capability gate.** Only proceed for an input if
   `window.isSecureContext && navigator.mediaDevices?.getUserMedia`. Otherwise
   inject nothing — no dead button on plain-HTTP or unsupported browsers, just
   manual entry. (`localhost` counts as a secure context for development; prod
   HTTPS is still pending per `docs/deploy.md` notes.)
3. For each eligible input, inject a "Scan QR" button immediately after it.
4. On click, build a lightweight modal overlay containing a live `<video>`
   (`facingMode: "environment"`), a short hint, and a Cancel button. Request
   the camera; on each `requestAnimationFrame`, draw the current frame to an
   offscreen `<canvas>` and pass its `ImageData` to `jsQR`.
5. On a decode result, run a client-side `normalizeMac()` (strip
   `:`/`-`/`.`/whitespace; if the remainder is exactly 12 hex digits, uppercase
   and re-insert colons — mirroring the server `normalize_mac`). If the result
   does **not** match the MAC pattern, **ignore it and keep scanning** — a
   stray non-module QR code never pollutes the field.
6. On a valid MAC: set `input.value`, dispatch an `input` event (so any
   listeners / form state update), stop all camera tracks, and close the
   overlay. The user reviews the filled value and submits the existing form.
7. `getUserMedia` rejection (permission denied, no camera): show an inline
   error inside the overlay with a Close button. Manual entry is unaffected.

The component is self-contained: it owns its overlay DOM, creates/revokes the
media stream, and cleans up on cancel/success/error.

### Marking the inputs (this controls scope)

The scanner targets `data-mac-scan`, applied to exactly the two "create a
module" inputs:

- **Registry form** (`modules.html`, rendered via `{{ form }}`):
  `ModuleForm.__init__` adds `self.fields["mac_address"].widget.attrs["data-mac-scan"] = "1"`.
- **Robot inline register form** (`robot.html`, a raw
  `<input name="mac_address">`): add `data-mac-scan` to the element.

`ModuleForm` is also used on the module **edit** page, so its rendered input
will carry the attribute there too. That is harmless and intentional to leave:
the scanner script is **not** included on `module_edit.html`, so the attribute
is inert. Scope ("robot page + registry") is enforced by *which templates load
the script*, not by the attribute.

### Loading the scripts

`robot.html` and `modules.html` extend `tournament/_base_tournament.html` and
override `{% block tournament_content %}`. `base.html` has no dedicated scripts
block; the established pattern (`match_results_entry.html`) appends
`<script ... defer></script>` at the end of the content block. We follow it:
append, at the end of `tournament_content` in both templates,

```html
<script src="{% static 'js/jsqr.min.js' %}" defer></script>
<script src="{% static 'js/mac_scanner.js' %}" defer></script>
```

Order matters: jsQR must be defined before `mac_scanner.js` runs; both `defer`
preserves document order.

## Files touched

| File | Change |
| --- | --- |
| `static/js/jsqr.min.js` | New — vendored jsQR (MIT). |
| `static/js/mac_scanner.js` | New — scanner component. |
| `soccer/inspection_forms.py` | `ModuleForm.__init__`: add `data-mac-scan` to `mac_address` widget. |
| `templates/soccer/inspection/robot.html` | `data-mac-scan` on inline MAC input; include the two scripts. |
| `templates/soccer/inspection/modules.html` | Include the two scripts. |
| `soccer/tests/test_inspection_*` | Template-presence tests (below). |

No model, migration, URL, or view changes.

## Testing

Automated (pytest, Django test client) — assert wiring, since the camera/jsQR
path has no JS test harness in the repo (no `package.json`):

- The robot inspection page and the module registry page render both
  `js/jsqr.min.js` and `js/mac_scanner.js`.
- The `mac_address` input on both pages renders with `data-mac-scan`.
- The module **edit** page does **not** include the scanner scripts (scope
  guard), even though its input carries the inert attribute.

Manual (documented, run once in a browser): on `localhost` (a secure context),
open a robot inspection page, click "Scan QR", grant the camera, point it at a
module QR (or any QR encoding `A1:B2:C3:D4:E5:F6`), and confirm the MAC input
fills with the normalized value and the overlay closes. Confirm a non-MAC QR is
ignored, and that denying the camera shows the inline error without breaking
manual entry.

## Out of scope / YAGNI

- No BLE name parsing (`RCJs-m_<MAC>`) — the QR is the plain MAC; we don't need
  to handle the advertised-name form.
- No 1D barcode support — modules only emit QR.
- No server-side change to accept a "scanned" flag or audit the input method.
- No scanner on the edit page (rare typo-fix path).

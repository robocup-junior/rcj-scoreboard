# Module MAC QR Scanner Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a scorekeeper fill a module's MAC field by scanning the QR code on the module's OLED, instead of typing it.

**Architecture:** Pure client-side progressive enhancement. A vendored jsQR decoder plus a small vanilla-JS component (`mac_scanner.js`) inject a "Scan QR" button next to inputs marked `data-mac-scan`, open a camera overlay, decode the QR, and drop the normalized MAC into the existing input. No server, model, URL, or view changes — the existing `ModuleForm` / `RobotModuleRegisterView` / `normalize_mac` remain the only authority.

**Tech Stack:** Django 6 templates, vanilla JS (no build step), vendored [jsQR](https://github.com/cozmo/jsQR) (MIT), `getUserMedia` + `<canvas>`, pytest + Django test client.

## Global Constraints

- Use **uv** for any Python commands (`uv run pytest ...`), never Poetry/pip.
- No AI attribution anywhere (commits, comments, PR text).
- Conventional Commits, with a body explaining why + what (wrap at 72 cols).
- The QR payload is the plain uppercase colon MAC `AA:BB:CC:DD:EE:FF` (verified in firmware) — no extraction needed; feed decoded text through `normalizeMac`.
- jsQR is **vendored locally** (`static/js/jsqr.min.js`), never loaded from a CDN at runtime.
- Scope is **robot inspection page + module registry only**. The module *edit* page must NOT load the scanner scripts. Scope is enforced by which templates include the script, not by the `data-mac-scan` attribute.
- Tests run on the plain static backend (already pinned in conftest), so `{% static %}` resolves without the vendored file existing — wiring tests can precede the JS files.

---

### Task 1: Wire the templates and form attribute (TDD)

Adds the `data-mac-scan` marker to the two "create a module" MAC inputs and includes the scanner scripts on exactly the robot inspection and module registry pages — proven by template-presence tests. The vendored JS does not need to exist yet for these tests to pass.

**Files:**
- Modify: `soccer/inspection_forms.py` (`ModuleForm.__init__`)
- Modify: `templates/soccer/inspection/robot.html` (inline MAC input + scripts at end of `tournament_content`)
- Modify: `templates/soccer/inspection/modules.html` (scripts at end of `tournament_content`)
- Test: `soccer/tests/test_inspection_mac_scanner.py` (new)

**Interfaces:**
- Consumes: existing URL names `soccer:robot_inspection` (kwargs `slug, abbrev, team_pk, number`), `soccer:inspection_modules` (kwargs `slug`), `soccer:inspection_module_edit` (kwargs `slug, pk`); factories `TournamentFactory`, `TeamFactory`, `UserFactory`, `TournamentMembershipFactory` from `core.tests.factories`; `LeagueInspectionProfileFactory`, `RobotFactory` from `soccer.tests.factories`; `Module` from `soccer.models`.
- Produces: rendered `<input ... name="mac_address" data-mac-scan ...>` on robot + registry pages; `<script src=".../js/jsqr.min.js">` and `<script src=".../js/mac_scanner.js">` on robot + registry pages, absent on the edit page.

- [ ] **Step 1: Write the failing tests**

Create `soccer/tests/test_inspection_mac_scanner.py`:

```python
"""The MAC QR scanner is wired into the right pages only (issue #67)."""

import pytest
from django.urls import reverse

from core.tests.factories import (
    TeamFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)
from soccer.models import Module
from soccer.tests.factories import LeagueInspectionProfileFactory, RobotFactory

pytestmark = pytest.mark.django_db


def _editor(tournament):
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role="editor")
    return user


def _robot_setup():
    profile = LeagueInspectionProfileFactory(robots_per_team=1)
    team = TeamFactory(league=profile.league)
    robot = RobotFactory(team=team, number=1)
    return profile.league, robot


def test_robot_inspection_page_loads_scanner(client):
    league, robot = _robot_setup()
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": robot.team.pk,
            "number": robot.number,
        },
    )
    html = client.get(url).content.decode()
    assert "js/jsqr.min.js" in html
    assert "js/mac_scanner.js" in html
    assert "data-mac-scan" in html


def test_module_registry_page_loads_scanner(client):
    tournament = TournamentFactory()
    client.force_login(_editor(tournament))
    url = reverse("soccer:inspection_modules", kwargs={"slug": tournament.slug})
    html = client.get(url).content.decode()
    assert "js/jsqr.min.js" in html
    assert "js/mac_scanner.js" in html
    assert "data-mac-scan" in html


def test_module_edit_page_has_no_scanner(client):
    # Scope guard: the edit page (rare typo-fix path) must not load the
    # scanner, even though ModuleForm's widget carries the inert attribute.
    tournament = TournamentFactory()
    module = Module.objects.create(tournament=tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(tournament))
    url = reverse(
        "soccer:inspection_module_edit",
        kwargs={"slug": tournament.slug, "pk": module.pk},
    )
    html = client.get(url).content.decode()
    assert "mac_scanner.js" not in html
    assert "jsqr.min.js" not in html
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `uv run pytest soccer/tests/test_inspection_mac_scanner.py -v`
Expected: `test_robot_inspection_page_loads_scanner` and `test_module_registry_page_loads_scanner` FAIL (assets/attribute absent); `test_module_edit_page_has_no_scanner` PASSES already.

- [ ] **Step 3: Add `data-mac-scan` to the ModuleForm widget**

In `soccer/inspection_forms.py`, in `ModuleForm.__init__`, after the existing `self.tournament = ...` assignment, add:

```python
        # The on-OLED QR scanner (static/js/mac_scanner.js) enhances any
        # input[data-mac-scan]. Marking the field here covers the registry
        # form; the robot inline form carries the attribute in its own
        # template. On the edit page the attribute is inert (no script).
        self.fields["mac_address"].widget.attrs["data-mac-scan"] = "1"
```

- [ ] **Step 4: Mark the robot inline input and include scripts on robot.html**

In `templates/soccer/inspection/robot.html`, change the inline MAC input (currently around line 103) to add the attribute:

```html
        <input type="text" name="mac_address" class="form-control" data-mac-scan
               placeholder="MAC (e.g. A1:B2:C3:D4:E5:F6)" aria-label="MAC address" required>
```

Then, immediately before the final `{% endblock %}` of `tournament_content` (after the Photos panel), add:

```html
  <script src="{% static 'js/jsqr.min.js' %}" defer></script>
  <script src="{% static 'js/mac_scanner.js' %}" defer></script>
```

If `robot.html` does not already `{% load static %}`, add `{% load static %}` on the second line (after `{% extends ... %}`).

- [ ] **Step 5: Include scripts on modules.html**

In `templates/soccer/inspection/modules.html`, immediately before the final `{% endblock %}` of `tournament_content`, add:

```html
  <script src="{% static 'js/jsqr.min.js' %}" defer></script>
  <script src="{% static 'js/mac_scanner.js' %}" defer></script>
```

If `modules.html` does not already `{% load static %}`, add `{% load static %}` on the second line (after `{% extends ... %}`).

- [ ] **Step 6: Run the tests to verify they pass**

Run: `uv run pytest soccer/tests/test_inspection_mac_scanner.py -v`
Expected: all three PASS.

- [ ] **Step 7: Run the broader inspection suite for regressions**

Run: `uv run pytest soccer/tests/ -q`
Expected: PASS (no regressions in module/inspection tests).

- [ ] **Step 8: Commit**

```bash
git add soccer/inspection_forms.py templates/soccer/inspection/robot.html \
        templates/soccer/inspection/modules.html \
        soccer/tests/test_inspection_mac_scanner.py
git commit -F - <<'EOF'
feat(soccer): wire MAC QR scanner into module entry pages (#67)

Module registration means typing a MAC by hand during inspection. This
wires a (still-to-be-added) client-side QR scanner into the two
module-creation inputs by marking them data-mac-scan and loading the
scanner scripts on those pages only.

- ModuleForm tags the mac_address widget with data-mac-scan
- robot.html marks its inline MAC input and loads jsqr.min.js +
  mac_scanner.js; modules.html loads the same scripts
- Edit page deliberately omits the scripts (scope guard), covered by
  template-presence tests
EOF
```

---

### Task 2: Vendor jsQR and add the scanner component

Adds the two static assets that make the wired-in attribute do something: the vendored decoder and the scanner component, plus its overlay CSS. Verified manually in a browser (no JS test harness exists in the repo).

**Files:**
- Create: `static/js/jsqr.min.js` (vendored, downloaded)
- Create: `static/js/mac_scanner.js`
- Modify: `static/css/rcj-theme.css` (append overlay styles)

**Interfaces:**
- Consumes: global `window.jsQR(data, width, height, opts)` from `jsqr.min.js`; inputs marked `data-mac-scan` (from Task 1).
- Produces: a "Scan QR" button (class `mac-scan-btn`) after each `data-mac-scan` input; an overlay using classes `mac-scan-overlay`, `mac-scan-body`, `mac-scan-video`, `mac-scan-hint`, `mac-scan-error`.

- [ ] **Step 1: Vendor jsQR**

Download the pinned UMD build (exposes the global `jsQR`) and minify it —
upstream jsQR 1.4.0 ships no minified dist, so the raw `dist/jsQR.js` is ~256 KB
unminified; minifying with terser roughly halves the payload every scorekeeper
downloads over a flaky venue network, and keeps the `.min.js` name honest:

```bash
curl -fsSL https://cdn.jsdelivr.net/npm/jsqr@1.4.0/dist/jsQR.js -o /tmp/jsQR.upstream.js
printf '/*! jsQR v1.4.0 | https://github.com/cozmo/jsQR | MIT License | vendored, minified with terser */\n' > static/js/jsqr.min.js
npx --yes terser@5 /tmp/jsQR.upstream.js -c -m >> static/js/jsqr.min.js
```

Verify it produced a real library (non-empty, defines the global):

```bash
test -s static/js/jsqr.min.js && grep -q "jsQR" static/js/jsqr.min.js && echo OK
```

Expected: `OK`. (jsQR 1.4.0 is MIT-licensed; the provenance/license header is
prepended above.)

- [ ] **Step 2: Write the scanner component**

Create `static/js/mac_scanner.js`:

```javascript
// Progressive-enhancement QR scanner for module MAC inputs (issue #67).
// Targets <input data-mac-scan>: injects a "Scan QR" button that opens a
// camera overlay, decodes a QR via the global jsQR, and fills the input
// with the normalized MAC. Requires a secure context + getUserMedia + the
// global jsQR (static/js/jsqr.min.js, loaded before this file). With any of
// those missing, inputs are untouched and manual typing still works.
(function () {
  "use strict";

  var MAC_RE = /^([0-9A-F]{2}:){5}[0-9A-F]{2}$/;

  // Mirror of soccer.inspection.normalize_mac: strip :/-/./whitespace; if
  // the remainder is exactly 12 hex digits, uppercase and re-colon it.
  // Anything else is upper-cased and will fail MAC_RE (so it is ignored).
  function normalizeMac(raw) {
    var stripped = raw.trim();
    var candidate = stripped.replace(/[:\-.\s]/g, "");
    if (/^[0-9A-Fa-f]{12}$/.test(candidate)) {
      candidate = candidate.toUpperCase();
      return candidate.match(/.{2}/g).join(":");
    }
    return stripped.toUpperCase();
  }

  function supported() {
    return (
      window.isSecureContext &&
      navigator.mediaDevices &&
      typeof navigator.mediaDevices.getUserMedia === "function" &&
      typeof window.jsQR === "function"
    );
  }

  function Scanner(input) {
    this.input = input;
    this.stream = null;
    this.raf = null;
    this.overlay = null;
    this.video = null;
    this.canvas = document.createElement("canvas");
    this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
  }

  Scanner.prototype.open = function () {
    this.buildOverlay();
    var self = this;
    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: "environment" } })
      .then(function (stream) {
        self.stream = stream;
        self.video.srcObject = stream;
        self.video.play();
        self.raf = requestAnimationFrame(self.tick.bind(self));
      })
      .catch(function () {
        self.showError("Camera unavailable. Check permissions, or type the MAC.");
      });
  };

  Scanner.prototype.tick = function () {
    var v = this.video;
    if (v && v.readyState === v.HAVE_ENOUGH_DATA) {
      this.canvas.width = v.videoWidth;
      this.canvas.height = v.videoHeight;
      this.ctx.drawImage(v, 0, 0, this.canvas.width, this.canvas.height);
      var img = this.ctx.getImageData(0, 0, this.canvas.width, this.canvas.height);
      var code = window.jsQR(img.data, img.width, img.height, {
        inversionAttempts: "dontInvert",
      });
      if (code) {
        var mac = normalizeMac(code.data);
        if (MAC_RE.test(mac)) {
          this.fill(mac);
          return;
        }
        // Non-MAC QR code: ignore and keep scanning.
      }
    }
    this.raf = requestAnimationFrame(this.tick.bind(this));
  };

  Scanner.prototype.fill = function (mac) {
    this.input.value = mac;
    this.input.dispatchEvent(new Event("input", { bubbles: true }));
    this.close();
    this.input.focus();
  };

  Scanner.prototype.close = function () {
    if (this.raf) cancelAnimationFrame(this.raf);
    this.raf = null;
    if (this.stream) {
      this.stream.getTracks().forEach(function (t) {
        t.stop();
      });
      this.stream = null;
    }
    if (this.overlay && this.overlay.parentNode) {
      this.overlay.parentNode.removeChild(this.overlay);
    }
    this.overlay = null;
  };

  Scanner.prototype.showError = function (msg) {
    if (!this.overlay) return;
    var box = this.overlay.querySelector(".mac-scan-body");
    box.innerHTML = "";
    var p = document.createElement("p");
    p.className = "mac-scan-error";
    p.textContent = msg;
    var close = document.createElement("button");
    close.type = "button";
    close.className = "btn btn-outline-secondary";
    close.textContent = "Close";
    close.addEventListener("click", this.close.bind(this));
    box.appendChild(p);
    box.appendChild(close);
  };

  Scanner.prototype.buildOverlay = function () {
    var self = this;
    var overlay = document.createElement("div");
    overlay.className = "mac-scan-overlay";

    var body = document.createElement("div");
    body.className = "mac-scan-body";

    var video = document.createElement("video");
    video.className = "mac-scan-video";
    video.setAttribute("playsinline", "");
    video.muted = true;

    var hint = document.createElement("p");
    hint.className = "mac-scan-hint";
    hint.textContent = "Point the camera at the module's QR code.";

    var cancel = document.createElement("button");
    cancel.type = "button";
    cancel.className = "btn btn-outline-secondary";
    cancel.textContent = "Cancel";
    cancel.addEventListener("click", this.close.bind(this));

    body.appendChild(video);
    body.appendChild(hint);
    body.appendChild(cancel);
    overlay.appendChild(body);
    overlay.addEventListener("click", function (e) {
      if (e.target === overlay) self.close();
    });

    document.body.appendChild(overlay);
    this.overlay = overlay;
    this.video = video;
  };

  function enhance(input) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-outline-secondary btn-sm mac-scan-btn";
    btn.textContent = "Scan QR";
    btn.addEventListener("click", function () {
      new Scanner(input).open();
    });
    input.insertAdjacentElement("afterend", btn);
  }

  function init() {
    if (!supported()) return;
    var inputs = document.querySelectorAll("input[data-mac-scan]");
    Array.prototype.forEach.call(inputs, enhance);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
```

- [ ] **Step 3: Add overlay styles**

Append to `static/css/rcj-theme.css`:

```css
/* Module MAC QR scanner (issue #67) */
.mac-scan-btn {
  margin-left: 0.5rem;
}
.mac-scan-overlay {
  position: fixed;
  inset: 0;
  z-index: 1080;
  display: flex;
  align-items: center;
  justify-content: center;
  background: rgba(0, 0, 0, 0.8);
  padding: 1rem;
}
.mac-scan-body {
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 0.75rem;
  max-width: 32rem;
  width: 100%;
}
.mac-scan-video {
  width: 100%;
  max-height: 70vh;
  border-radius: 0.5rem;
  background: #000;
  object-fit: cover;
}
.mac-scan-hint {
  color: #fff;
  margin: 0;
  text-align: center;
}
.mac-scan-error {
  color: #fff;
  margin: 0;
  text-align: center;
}
```

- [ ] **Step 4: Collect static and confirm the assets resolve**

Run: `uv run python manage.py collectstatic --noinput`
Expected: completes without error; `js/jsqr.min.js` and `js/mac_scanner.js` are copied.

- [ ] **Step 5: Manual browser verification (documented, run once)**

Start the dev server (`localhost` is a secure context, so the camera works):

Run: `uv run python manage.py runserver`

Then, as an editor:
1. Open a robot inspection page (League → Inspection → a robot). Confirm a "Scan QR" button appears next to the inline "MAC" input, and another on the module registry page (`.../modules/`).
2. Click "Scan QR", grant camera access, and point it at a module's OLED QR (or any QR encoding `A1:B2:C3:D4:E5:F6`). Confirm the MAC input fills with `A1:B2:C3:D4:E5:F6` and the overlay closes.
3. Point it at an unrelated QR code (e.g. a URL); confirm the field is NOT filled and scanning continues.
4. Reopen, deny camera permission; confirm the overlay shows "Camera unavailable…" with a Close button and manual typing still works.
5. Confirm the module *edit* page has no "Scan QR" button.

- [ ] **Step 6: Run the full test suite**

Run: `uv run pytest -q`
Expected: PASS.

- [ ] **Step 7: Commit**

```bash
git add static/js/jsqr.min.js static/js/mac_scanner.js static/css/rcj-theme.css
git commit -F - <<'EOF'
feat(soccer): add the client-side MAC QR scanner component (#67)

Adds the assets that make data-mac-scan inputs scannable: vendored jsQR
and a vanilla-JS component that opens a camera overlay, decodes the
module's on-OLED QR, and fills the MAC field with the normalized value.

- Vendor jsQR 1.4.0 (MIT) at static/js/jsqr.min.js (no runtime CDN)
- mac_scanner.js: capability-gated button, getUserMedia overlay, jsQR
  decode loop, MAC-only normalize/validate (mirrors normalize_mac),
  ignores non-MAC codes, graceful camera-denied path
- Overlay styles in rcj-theme.css
EOF
```

---

## Self-Review

**Spec coverage:**
- QR-is-plain-MAC → `normalizeMac` + `MAC_RE`, no extraction (Task 2 Step 2). ✓
- Vendored jsQR, no runtime CDN → Task 2 Step 1. ✓
- Progressive enhancement / capability gate → `supported()` (Task 2 Step 2). ✓
- Scope = robot + registry, edit excluded → Task 1 (includes + edit-exclusion test). ✓
- `data-mac-scan` marker on registry (form) and robot (template) inputs → Task 1 Steps 3–4. ✓
- Ignore non-MAC codes; graceful camera-denied → Task 2 Step 2 (`tick`, `showError`) + manual verification Step 5. ✓
- Testing: template-presence pytest + documented manual scan → Task 1 tests + Task 2 Step 5. ✓
- No model/migration/URL/view change → confirmed; only forms/templates/static touched. ✓

**Placeholder scan:** No TBD/TODO; all code blocks are complete.

**Type consistency:** `normalizeMac`, `MAC_RE`, `supported`, `Scanner`, overlay class names, and `data-mac-scan` are used identically across tasks.

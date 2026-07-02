# Inspection Find Robot by Module QR Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let inspectors scan or type a module MAC address from a league inspection dashboard and be forwarded to the robot currently assigned to that module.

**Architecture:** Add a league-scoped, editor-gated GET forwarding endpoint that normalizes a submitted MAC, resolves it against tournament-scoped modules, validates that the assigned robot belongs to the current league and profile, then redirects to the robot inspection page. The dashboard gets a small GET form; the existing MAC QR scanner gains a submit-on-fill mode for that form while preserving the current fill-only behavior on module registration inputs.

**Tech Stack:** Django templates/views/URL routing, existing `jsQR` browser scanner, pytest + pytest-django, ruff.

## Global Constraints

- No QR payload change: scanned QR data is still the module MAC address.
- No public JSON lookup API: the feature is an HTML GET forwarding flow.
- No module assignment changes: unknown/unassigned/wrong-league/surplus modules fail with messages; they are not repaired or assigned.
- Endpoint must be editor-gated and scoped to the current tournament + league.
- Successful scan/lookup always opens today's editable robot inspection page, not a historical `?date=` page.
- Existing `input[data-mac-scan]` behavior remains fill-only.
- Conventional Commits; no AI attribution.

---

## File structure

- `soccer/tests/test_inspection_qr_forward.py` — new endpoint behavior tests for success, normalization, and every failure case.
- `soccer/tests/test_inspection_mac_scanner.py` — add one dashboard wiring test for the GET form and scanner assets.
- `soccer/inspection_views.py` — import `re`, `MAC_PATTERN`, and `normalize_mac`; add `InspectionScanRobotView` beside `LeagueInspectionDashboardView`.
- `soccer/urls.py` — add `inspection_scan_robot` before the robot detail route.
- `templates/soccer/inspection/dashboard.html` — load `static`, add the toolbar lookup form, load `jsqr.min.js` and `mac_scanner.js`.
- `static/js/mac_scanner.js` — add submit-on-fill mode for `input[data-mac-scan-submit]`.

---

### Task 1: Server forwarding endpoint

**Files:**
- Create: `soccer/tests/test_inspection_qr_forward.py`
- Modify: `soccer/inspection_views.py`
- Modify: `soccer/urls.py`

**Interfaces:**
- Produces URL name: `soccer:inspection_scan_robot`.
- Produces view: `InspectionScanRobotView(EditorRequiredMixin, _LeagueScopedMixin, View)`.
- Consumes query parameter: `mac_address`.
- Redirects success to `soccer:robot_inspection`.
- Redirects failures to `soccer:inspection_dashboard` with Django messages.

- [ ] **Step 1: Write the failing endpoint tests**

Create `soccer/tests/test_inspection_qr_forward.py`:

```python
import pytest
from django.urls import reverse

from core.tests.factories import (
    LeagueFactory,
    TeamFactory,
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


def _scan_url(league):
    return reverse(
        "soccer:inspection_scan_robot",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _dashboard_url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )


def _robot_url(league, robot):
    return reverse(
        "soccer:robot_inspection",
        kwargs={
            "slug": league.tournament.slug,
            "abbrev": league.abbrev,
            "team_pk": robot.team.pk,
            "number": robot.number,
        },
    )


def _assigned_module_setup(*, robots_per_team=2, robot_number=1):
    profile = LeagueInspectionProfileFactory(robots_per_team=robots_per_team)
    league = profile.league
    team = TeamFactory(league=league)
    robot = RobotFactory(team=team, number=robot_number)
    module = Module.objects.create(
        tournament=league.tournament,
        mac_address="A1:B2:C3:D4:E5:F6",
        robot=robot,
    )
    return league, robot, module


def test_scan_redirects_assigned_module_to_robot_inspection(client):
    league, robot, module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address})

    assert resp.status_code in (301, 302)
    assert resp["Location"] == _robot_url(league, robot)


def test_scan_normalizes_lowercase_unseparated_mac(client):
    league, robot, _module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "a1b2c3d4e5f6"})

    assert resp.status_code in (301, 302)
    assert resp["Location"] == _robot_url(league, robot)


def test_scan_invalid_mac_returns_dashboard_message(client):
    league, _robot, _module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "not a mac"}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Scanned QR code is not a valid module MAC address." in resp.content


def test_scan_unknown_mac_returns_dashboard_message(client):
    league, _robot, _module = _assigned_module_setup()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "AA:BB:CC:DD:EE:FF"}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"No registered module with MAC AA:BB:CC:DD:EE:FF." in resp.content


def test_scan_unassigned_module_returns_dashboard_message(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    module = Module.objects.create(tournament=league.tournament, mac_address="A1:B2:C3:D4:E5:F6")
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Module A1:B2:C3:D4:E5:F6 is registered but not assigned to a robot." in resp.content


def test_scan_module_from_other_league_returns_dashboard_message(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    other_league = LeagueFactory(tournament=league.tournament, abbrev="OTHER")
    LeagueInspectionProfileFactory(league=other_league)
    other_team = TeamFactory(league=other_league, name="Other Team")
    other_robot = RobotFactory(team=other_team, number=1)
    module = Module.objects.create(
        tournament=league.tournament,
        mac_address="A1:B2:C3:D4:E5:F6",
        robot=other_robot,
    )
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Module A1:B2:C3:D4:E5:F6 belongs to OTHER/Other Team, not this league." in resp.content


def test_scan_surplus_robot_returns_dashboard_message(client):
    league, _robot, module = _assigned_module_setup(robots_per_team=1, robot_number=2)
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": module.mac_address}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"Module A1:B2:C3:D4:E5:F6 belongs to a robot outside this league&#x27;s inspection profile." in resp.content


def test_scan_without_profile_returns_dashboard_message(client):
    league = LeagueFactory()
    client.force_login(_editor(league.tournament))

    resp = client.get(_scan_url(league), {"mac_address": "A1:B2:C3:D4:E5:F6"}, follow=True)

    assert resp.redirect_chain[-1][0] == _dashboard_url(league)
    assert b"League is not inspectable." in resp.content
```

- [ ] **Step 2: Run the endpoint tests to verify they fail**

Run:

```bash
uv run pytest soccer/tests/test_inspection_qr_forward.py -q
```

Expected: FAIL during URL reversing with `Reverse for 'inspection_scan_robot' not found`.

- [ ] **Step 3: Implement the forwarding view**

In `soccer/inspection_views.py`, change the imports near the top:

```python
import datetime
import re
```

Change the inspection helper import to include the MAC helpers:

```python
from soccer.inspection import (
    MAC_PATTERN,
    day_bounds,
    ensure_robots,
    normalize_mac,
    team_inspection_status,
    tournament_today,
    tournament_tz,
)
```

Add this class immediately after `LeagueInspectionDashboardView`:

```python
class InspectionScanRobotView(EditorRequiredMixin, _LeagueScopedMixin, View):
    """Resolve a scanned module MAC to the current league's robot page."""

    def get(self, request, *args, **kwargs):
        league = self.get_league()
        dashboard = self._dashboard_redirect()
        raw = request.GET.get("mac_address", "")
        mac = normalize_mac(raw)
        if not re.fullmatch(MAC_PATTERN, mac):
            messages.error(request, "Scanned QR code is not a valid module MAC address.")
            return dashboard

        profile = getattr(league, "inspection_profile", None)
        if profile is None:
            messages.error(request, "League is not inspectable.")
            return dashboard

        module = (
            Module.objects.select_related("robot", "robot__team", "robot__team__league")
            .filter(tournament=self.tournament, mac_address__iexact=mac)
            .first()
        )
        if module is None:
            messages.error(request, f"No registered module with MAC {mac}.")
            return dashboard
        if module.robot is None:
            messages.error(request, f"Module {mac} is registered but not assigned to a robot.")
            return dashboard

        robot = module.robot
        if robot.team.league_id != league.id:
            messages.error(
                request,
                f"Module {mac} belongs to {robot.team.league.abbrev}/{robot.team.name}, "
                "not this league.",
            )
            return dashboard
        if robot.number > profile.robots_per_team:
            messages.error(
                request,
                f"Module {mac} belongs to a robot outside this league's inspection profile.",
            )
            return dashboard

        return redirect(
            "soccer:robot_inspection",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            team_pk=robot.team.pk,
            number=robot.number,
        )

    def _dashboard_redirect(self):
        return redirect(
            "soccer:inspection_dashboard",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )
```

- [ ] **Step 4: Add the URL route**

In `soccer/urls.py`, insert the scan route immediately after the dashboard route and before the robot detail route:

```python
    path(
        "leagues/<str:abbrev>/inspection/scan/",
        inspection_views.InspectionScanRobotView.as_view(),
        name="inspection_scan_robot",
    ),
```

- [ ] **Step 5: Run endpoint tests to verify they pass**

Run:

```bash
uv run pytest soccer/tests/test_inspection_qr_forward.py -q
```

Expected: all tests PASS.

- [ ] **Step 6: Commit Task 1**

```bash
git add soccer/tests/test_inspection_qr_forward.py soccer/inspection_views.py soccer/urls.py
git commit -F - <<'EOF'
feat(soccer): forward inspection module QR scans

Previously inspectors had to pick the team and robot manually from the
inspection dashboard. This adds a league-scoped MAC forwarding endpoint so a
scanned module QR can open the assigned robot directly.

- Add `inspection_scan_robot` GET route and resolver view
- Normalize MAC input and reject invalid, unknown, unassigned, wrong-league,
  and out-of-profile modules with dashboard messages
- Cover success and failure cases with focused inspection QR tests
EOF
```

---

### Task 2: Dashboard form and scanner submit mode

**Files:**
- Modify: `soccer/tests/test_inspection_mac_scanner.py`
- Modify: `templates/soccer/inspection/dashboard.html`
- Modify: `static/js/mac_scanner.js`

**Interfaces:**
- Consumes URL name: `soccer:inspection_scan_robot` from Task 1.
- Produces template marker: `input[data-mac-scan-submit]`.
- Preserves existing marker: `input[data-mac-scan]`.

- [ ] **Step 1: Write the failing dashboard scanner wiring test**

Append this test to `soccer/tests/test_inspection_mac_scanner.py` after `test_module_registry_page_loads_scanner`:

```python
def test_inspection_dashboard_loads_scan_forward_form(client):
    profile = LeagueInspectionProfileFactory()
    league = profile.league
    client.force_login(_editor(league.tournament))
    url = reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )

    html = client.get(url).content.decode()
    scan_url = reverse(
        "soccer:inspection_scan_robot",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
    assert scan_url in html
    assert "js/jsqr.min.js" in html
    assert "js/mac_scanner.js" in html
    assert "data-mac-scan-submit" in html
    assert 'name="mac_address"' in html
```

- [ ] **Step 2: Run the dashboard scanner test to verify it fails**

Run:

```bash
uv run pytest soccer/tests/test_inspection_mac_scanner.py::test_inspection_dashboard_loads_scan_forward_form -q
```

Expected: FAIL because the dashboard does not yet render `data-mac-scan-submit` or scanner assets.

- [ ] **Step 3: Add the dashboard lookup form and scanner assets**

In `templates/soccer/inspection/dashboard.html`, add `{% load static %}` after the `extends` line:

```django
{% extends "tournament/_base_tournament.html" %}
{% load static %}
```

Inside the `.mre-toolbar`, after the date chooser `</form>` and before the `{% if is_past %}` block, add:

```django
    <form method="get" class="mre-toolbar-group"
          action="{% url 'soccer:inspection_scan_robot' slug=tournament.slug abbrev=league.abbrev %}"
          aria-label="Find robot by module QR">
      <span class="mre-toolbar-label">Find robot by module QR</span>
      <input type="text" name="mac_address" maxlength="17"
             class="form-control form-control-sm" data-mac-scan-submit
             placeholder="Module MAC" aria-label="Module MAC address" required>
      <button class="btn btn-sm btn-outline-primary" type="submit">Find</button>
    </form>
```

At the bottom of `templates/soccer/inspection/dashboard.html`, just before `{% endblock %}`, add:

```django
  <script src="{% static 'js/jsqr.min.js' %}" defer></script>
  <script src="{% static 'js/mac_scanner.js' %}" defer></script>
```

- [ ] **Step 4: Extend the scanner for submit-on-fill mode**

In `static/js/mac_scanner.js`, change the `Scanner` constructor and `fill` method:

```javascript
  function Scanner(input, options) {
    this.input = input;
    this.submitOnFill = !!(options && options.submitOnFill);
    this.stream = null;
    this.raf = null;
    this.overlay = null;
    this.video = null;
    this.closed = false;
    this.onKeydown = null;
    this.lastDecode = 0;
    this.canvas = document.createElement("canvas");
    this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
  }
```

```javascript
  Scanner.prototype.fill = function (mac) {
    this.input.value = mac;
    this.input.dispatchEvent(new Event("input", { bubbles: true }));
    this.close();
    if (this.submitOnFill && this.input.form) {
      if (typeof this.input.form.requestSubmit === "function") {
        this.input.form.requestSubmit();
      } else {
        this.input.form.submit();
      }
      return;
    }
    this.input.focus();
  };
```

Replace the `enhance` function with:

```javascript
  function enhance(input, options) {
    var btn = document.createElement("button");
    btn.type = "button";
    btn.className = "btn btn-outline-secondary btn-sm mac-scan-btn";
    btn.textContent = "Scan QR";
    btn.addEventListener("click", function () {
      if (activeScanner) activeScanner.close();
      activeScanner = new Scanner(input, options);
      activeScanner.open();
    });
    input.insertAdjacentElement("afterend", btn);
  }
```

Replace `init()` with:

```javascript
  function init() {
    if (!supported()) return;
    var fillOnlyInputs = document.querySelectorAll("input[data-mac-scan]");
    Array.prototype.forEach.call(fillOnlyInputs, function (input) {
      enhance(input, { submitOnFill: false });
    });
    var submitInputs = document.querySelectorAll("input[data-mac-scan-submit]");
    Array.prototype.forEach.call(submitInputs, function (input) {
      enhance(input, { submitOnFill: true });
    });
  }
```

- [ ] **Step 5: Run dashboard scanner test to verify it passes**

Run:

```bash
uv run pytest soccer/tests/test_inspection_mac_scanner.py::test_inspection_dashboard_loads_scan_forward_form -q
```

Expected: PASS.

- [ ] **Step 6: Run scanner and endpoint regression tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_mac_scanner.py soccer/tests/test_inspection_qr_forward.py -q
```

Expected: all tests PASS.

- [ ] **Step 7: Commit Task 2**

```bash
git add soccer/tests/test_inspection_mac_scanner.py templates/soccer/inspection/dashboard.html static/js/mac_scanner.js
git commit -F - <<'EOF'
feat(soccer): scan module QR from inspection dashboard

Previously the module QR scanner only filled MAC inputs on module registration
flows. This wires the inspection dashboard to the same scanner so a scanned MAC
submits to the robot forwarding endpoint.

- Add the dashboard MAC lookup form and scanner assets
- Add `data-mac-scan-submit` mode that submits the form after a valid scan
- Keep existing `data-mac-scan` inputs fill-only and covered by regression tests
EOF
```

---

### Task 3: Verification and cleanup

**Files:**
- Verify: `soccer/inspection_views.py`
- Verify: `soccer/urls.py`
- Verify: `templates/soccer/inspection/dashboard.html`
- Verify: `static/js/mac_scanner.js`
- Verify: `soccer/tests/test_inspection_qr_forward.py`
- Verify: `soccer/tests/test_inspection_mac_scanner.py`

**Interfaces:**
- Confirms all endpoint and scanner contracts from Tasks 1–2.

- [ ] **Step 1: Run focused tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_qr_forward.py soccer/tests/test_inspection_mac_scanner.py soccer/tests/test_inspection_nav.py -q
```

Expected: all tests PASS.

- [ ] **Step 2: Run lint and format check on touched Python files**

Run:

```bash
uv run ruff check soccer/inspection_views.py soccer/urls.py soccer/tests/test_inspection_qr_forward.py soccer/tests/test_inspection_mac_scanner.py && uv run ruff format --check soccer/inspection_views.py soccer/urls.py soccer/tests/test_inspection_qr_forward.py soccer/tests/test_inspection_mac_scanner.py
```

Expected: ruff check PASS; format check PASS.

- [ ] **Step 3: Run the broader inspection test slice**

Run:

```bash
uv run pytest soccer/tests/test_inspection_*.py -q
```

Expected: all inspection tests PASS.

- [ ] **Step 4: Commit any cleanup**

If Steps 1–3 required edits, commit only those edits:

```bash
git add soccer/inspection_views.py soccer/urls.py templates/soccer/inspection/dashboard.html static/js/mac_scanner.js soccer/tests/test_inspection_qr_forward.py soccer/tests/test_inspection_mac_scanner.py
git commit -F - <<'EOF'
fix(soccer): clean up inspection QR forwarding

Previously the focused implementation needed final verification cleanup; this
commit keeps the scanner and endpoint behavior aligned with the tested contract.
No product behavior is added beyond the approved QR forwarding flow.

- Apply formatter or small verification-driven fixes
- Keep endpoint, dashboard, and scanner tests passing together
EOF
```

If Steps 1–3 pass without edits, skip this commit.

---

## Self-review

**Spec coverage:** The plan covers the approved endpoint-based design: dashboard scan/typed MAC sends `mac_address` to `inspection_scan_robot`; server-side normalization and tournament/league/profile checks decide redirects; JavaScript only submits the existing form after a valid scan; no JSON API or module assignment behavior is added.

**Placeholder scan:** No task uses `TBD`, `TODO`, `implement later`, `fill in details`, `appropriate error handling`, or `similar to`. Each code change includes concrete code and each verification step names an exact command and expected result.

**Type consistency:** URL name `soccer:inspection_scan_robot`, query key `mac_address`, template marker `data-mac-scan-submit`, view class `InspectionScanRobotView`, and scanner option `submitOnFill` are used consistently across tests, template, view, URL config, and JavaScript.

# Inspection Redirects Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** After saving a robot inspection, keep inspectors on the same team by redirecting to a sibling robot that is missing or failed today, and return to the dashboard only once all siblings are cleared.

**Architecture:** Keep the behavior local to `RobotInspectionView`. Add focused redirect tests first, then add one private helper that finds the first same-team fielded sibling whose current-day inspection result is not cleared. Reuse `Inspection.OK_RESULTS` so `PASS` and `CONDITIONAL` remain the single source of truth for cleared inspection results.

**Tech Stack:** Django 6 class-based views, pytest-django, factory-boy test factories, existing `soccer` app inspection models and URL names.

## Global Constraints

- Scope is Soccer inspection workflow in `rcj-scoreboard`.
- No model or migration changes.
- No change to `team_inspection_status` semantics.
- No hard blocking of matches or result entry.
- No new UI controls beyond the redirect behavior.
- Preserve current validation, save, photo-adoption, messages, permissions, and dashboard behavior.
- Invalid form submissions must re-render the current robot page with errors and must not redirect.
- Missing inspections and failed inspections both count as needing attention.
- `Inspection.OK_RESULTS` is authoritative for cleared results: `PASS` and `CONDITIONAL` are cleared; `FAIL` is not cleared.
- Implementation verification command: `uv run pytest soccer/tests/test_inspection_record_view.py`.

---

## File Structure

- Modify `soccer/tests/test_inspection_record_view.py`
  - Responsibility: prove the POST redirect contract before implementation.
  - Add one setup helper for variable `robots_per_team`, one dashboard URL helper, and focused redirect tests.
  - Extend the existing invalid-form test with an explicit no-redirect assertion.

- Modify `soccer/inspection_views.py`
  - Responsibility: keep the inspection save transaction unchanged, then choose the success redirect.
  - Add a private `RobotInspectionView._next_uncleared_robot_number(profile, robot, date) -> int | None` helper.
  - Replace the unconditional success redirect with sibling-or-dashboard redirect selection.

No files are created for runtime code. The existing spec remains `docs/superpowers/specs/2026-07-02-inspection-redirects-design.md`.

---

### Task 1: Robot Inspection Save Redirect

**Files:**
- Modify: `soccer/tests/test_inspection_record_view.py`
- Modify: `soccer/inspection_views.py`

**Interfaces:**
- Consumes:
  - Existing `RobotInspectionView.post(self, request, *args, **kwargs)` success path.
  - Existing `RobotInspectionView._other_robot_numbers(profile, robot) -> list[int]` pattern for same-team sibling numbers.
  - Existing `Inspection.OK_RESULTS` set.
  - Existing URL names `soccer:robot_inspection` and `soccer:inspection_dashboard`.
- Produces:
  - New private helper `RobotInspectionView._next_uncleared_robot_number(profile, robot, date) -> int | None`.
  - POST success redirect contract: sibling needing attention first, dashboard otherwise.

- [ ] **Step 1: Write the failing redirect tests**

In `soccer/tests/test_inspection_record_view.py`, update the imports at the top from:

```python
from soccer.models import Inspection, InspectionMeasurement
```

to:

```python
from soccer.inspection import tournament_today
from soccer.models import Inspection, InspectionMeasurement
```

Add these helpers after the existing `_setup()` helper:

```python
def _setup_with_robots(robots_per_team):
    profile = LeagueInspectionProfileFactory(category="infrared", robots_per_team=robots_per_team)
    team = TeamFactory(league=profile.league)
    return profile.league, team


def _dashboard_url(league):
    return reverse(
        "soccer:inspection_dashboard",
        kwargs={"slug": league.tournament.slug, "abbrev": league.abbrev},
    )
```

Add these tests after `test_post_creates_inspection_and_measurements`:

```python
def test_post_redirects_to_missing_sibling_robot(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=2)


def test_post_redirects_to_failed_sibling_robot(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))
    robot_2 = team.robots.get(number=2)
    Inspection.objects.create(
        robot=robot_2,
        inspection_date=tournament_today(league.tournament),
        result=Inspection.Result.FAIL,
    )

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=2)


def test_post_redirects_to_dashboard_when_sibling_passed(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))
    robot_2 = team.robots.get(number=2)
    Inspection.objects.create(
        robot=robot_2,
        inspection_date=tournament_today(league.tournament),
        result=Inspection.Result.PASS,
    )

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _dashboard_url(league)


def test_post_redirects_to_dashboard_when_sibling_conditional(client):
    league, team = _setup_with_robots(2)
    client.force_login(_editor(league.tournament))
    client.get(_url(league, team, number=2))
    robot_2 = team.robots.get(number=2)
    Inspection.objects.create(
        robot=robot_2,
        inspection_date=tournament_today(league.tournament),
        result=Inspection.Result.CONDITIONAL,
    )

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _dashboard_url(league)


def test_post_redirects_to_dashboard_for_single_robot_team(client):
    league, team = _setup()
    client.force_login(_editor(league.tournament))

    resp = client.post(
        _url(league, team, number=1),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _dashboard_url(league)


def test_post_redirects_to_lowest_numbered_uncleared_sibling(client):
    league, team = _setup_with_robots(3)
    client.force_login(_editor(league.tournament))

    resp = client.post(
        _url(league, team, number=2),
        {"crit_weight_g": "1400", "result": Inspection.Result.PASS},
    )

    assert resp.status_code in (302, 303)
    assert resp["Location"] == _url(league, team, number=1)
```

Update the existing `test_post_without_result_rerenders_no_inspection` by adding this assertion immediately after `assert resp.status_code == 200`:

```python
    assert "Location" not in resp.headers
```

- [ ] **Step 2: Run tests to verify the new redirect tests fail for the current behavior**

Run:

```bash
uv run pytest soccer/tests/test_inspection_record_view.py \
  -k "redirects_to_missing_sibling_robot or redirects_to_failed_sibling_robot or redirects_to_dashboard_when_sibling_passed or redirects_to_dashboard_when_sibling_conditional or redirects_to_dashboard_for_single_robot_team or redirects_to_lowest_numbered_uncleared_sibling or post_without_result" -v
```

Expected result before implementation:

- `test_post_redirects_to_missing_sibling_robot` fails because `resp["Location"]` is the inspection dashboard instead of robot 2.
- `test_post_redirects_to_failed_sibling_robot` fails because `resp["Location"]` is the inspection dashboard instead of robot 2.
- `test_post_redirects_to_lowest_numbered_uncleared_sibling` fails because `resp["Location"]` is the inspection dashboard instead of robot 1.
- Tests where the sibling is `PASS`, sibling is `CONDITIONAL`, single-robot team, and invalid form may already pass; that is acceptable because they lock existing behavior.

- [ ] **Step 3: Implement the redirect helper and success redirect selection**

In `soccer/inspection_views.py`, replace the existing success redirect at the end of `RobotInspectionView.post()`:

```python
        messages.success(request, f"Inspection saved for robot {robot.number}.")
        return redirect(
            "soccer:inspection_dashboard",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )
```

with:

```python
        messages.success(request, f"Inspection saved for robot {robot.number}.")
        next_number = self._next_uncleared_robot_number(profile, robot, today)
        if next_number is not None:
            return redirect(
                "soccer:robot_inspection",
                slug=self.tournament.slug,
                abbrev=self.get_league().abbrev,
                team_pk=robot.team_id,
                number=next_number,
            )
        return redirect(
            "soccer:inspection_dashboard",
            slug=self.tournament.slug,
            abbrev=self.get_league().abbrev,
        )
```

Add this helper below `_other_robot_numbers()` and above `_render()` in `RobotInspectionView`:

```python
    @staticmethod
    def _next_uncleared_robot_number(profile, robot, date):
        candidate_numbers = [
            n for n in range(1, profile.robots_per_team + 1) if n != robot.number
        ]
        if not candidate_numbers:
            return None

        results_by_number = dict(
            Inspection.objects.filter(
                robot__team=robot.team,
                robot__number__in=candidate_numbers,
                inspection_date=date,
            ).values_list("robot__number", "result")
        )
        for number in candidate_numbers:
            if results_by_number.get(number) not in Inspection.OK_RESULTS:
                return number
        return None
```

This implementation deliberately needs only the inspection-result query. A missing `Robot` row and an existing robot with no inspection both produce no result for that number, and both must redirect to that number.

- [ ] **Step 4: Run the focused redirect tests**

Run:

```bash
uv run pytest soccer/tests/test_inspection_record_view.py \
  -k "redirects_to_missing_sibling_robot or redirects_to_failed_sibling_robot or redirects_to_dashboard_when_sibling_passed or redirects_to_dashboard_when_sibling_conditional or redirects_to_dashboard_for_single_robot_team or redirects_to_lowest_numbered_uncleared_sibling or post_without_result" -v
```

Expected result after implementation:

- All selected tests pass.

- [ ] **Step 5: Run the full affected test file**

Run:

```bash
uv run pytest soccer/tests/test_inspection_record_view.py
```

Expected result:

- Entire file passes.
- Existing tests for save, reinspection, invalid form handling, read-only historical records, photo adoption, and audit logging remain green.

- [ ] **Step 6: Commit the implementation**

Run:

```bash
git add soccer/inspection_views.py soccer/tests/test_inspection_record_view.py
git commit -F - <<'EOF'
fix: redirect inspection saves to uncleared sibling

Previously every robot inspection save returned inspectors to the league
inspection dashboard. This commit keeps the save workflow on the same
team while another fielded robot is missing or failed today.

- Add redirect tests for missing, failed, cleared, and single-robot cases
- Choose the lowest-numbered sibling whose result is not in `Inspection.OK_RESULTS`
- Preserve invalid-form rendering and the dashboard fallback
EOF
```

# Inspection: dimension & ball-zone criteria as pass/fail

**Date:** 2026-06-19
**Issues:** #63 (combine diameter + height into one pass/fail), #65 (convert
ball-capturing zone to pass/fail)

## Problem

The soccer robot inspection record currently asks scrutineers to measure and
type the robot's diameter, height, and ball-capturing-zone reach as numbers,
which the app then compares against the rule limits (6.2.1 dimensions, ball
zone). Scrutineers want fewer numeric fields: in practice they eyeball the
robot against a gauge and record a verdict, not a measurement. Two issues ask
to replace the numeric fields with simple pass/fail checkboxes:

- **#65** — ball-capturing zone becomes a single pass/fail.
- **#63** — diameter and height collapse into one combined pass/fail.

## Background: how inspection criteria work

Inspection is fully template-driven. Each inspectable property is a frozen
`Criterion(key, label, kind, unit, limit, expected)` in
`soccer/inspection_criteria.py`, grouped into per-category `TEMPLATES`
(`vision`, `infrared`). Everything downstream is generic over that template:

- `build_inspection_form_class(category)` (`soccer/inspection_forms.py`) emits a
  field per criterion — `NUMBER` → `DecimalField`, `BOOL` → `NullBooleanField`
  (Unknown / Yes / No) — named `crit_<key>`.
- The record view stores one `InspectionMeasurement` per criterion keyed by
  `criterion_key`, with `value_number` / `value_bool` / `passed`.
- `Criterion.evaluate()` decides pass/fail: `NUMBER` passes when
  `value <= limit`; `BOOL` passes when `value == expected`.
- The Pass-contradicts-a-failing-measurement guardrail and the read-only
  history page both iterate `template_for(category)`.

Because the machinery is generic, converting a criterion from `NUMBER` to
`BOOL` is a template edit — no model, view, migration, or template change.

## Design

Edit the two `TEMPLATES` tuples in `soccer/inspection_criteria.py`:

```python
"vision": (
    Criterion("dimensions_ok", "Diameter & height ≤ 18 cm", BOOL),
    Criterion("ball_zone_ok", "Ball-capturing zone ≤ 1.5 cm", BOOL),
    *_SHARED,
),
"infrared": (
    Criterion("dimensions_ok", "Diameter & height ≤ 22 cm", BOOL),
    Criterion("weight_g", "Weight (max)", NUMBER, "g", limit=1500.0),
    Criterion("ball_zone_ok", "Ball-capturing zone ≤ 1.5 cm", BOOL),
    Criterion("no_ir_emission", "No IR-emitting components", BOOL),
    *_SHARED,
),
```

Decisions:

- **New keys** `dimensions_ok` and `ball_zone_ok` retire `diameter_cm`,
  `height_cm`, and `ball_zone_cm`. A new key (rather than reusing `*_cm`) keeps
  the stored kind honest: the suffix no longer implies a measurement.
- **One combined pass/fail for dimensions** (#63) — a single BOOL; the
  individual diameter/height numbers are no longer recorded.
- **Limit embedded in the label** — since the app no longer enforces the
  numeric limit, the label carries the rule threshold so the scrutineer sees it
  at a glance. The combined dimensions limit is category-specific (18 cm vision,
  22 cm infrared); ball zone is 1.5 cm in both.
- BOOL criteria use the default `expected=True`: "Pass" means within limit.
- `weight_g` (infrared, #64) and `voltage_v` (shared) stay as `NUMBER`.

## Test impact

`diameter_cm` is currently the canonical `NUMBER` fixture across the suite, so
its removal forces rework even though no production code beyond the template
changes:

- `test_inspection_criteria.py` — assert the new keys and `BOOL` kinds; drop the
  `diameter_cm.limit` / `ball_zone_cm.limit` assertions.
- `test_inspection_record_view.py`, `test_inspection_forms.py`,
  `test_inspection_record_form.py`, `test_inspection_models.py` — repoint the
  generic NUMBER-behaviour tests (sign-typo rejection, pass/fail evaluation,
  Pass-contradicts guardrail) from `crit_diameter_cm` to a surviving NUMBER
  criterion: `crit_voltage_v` (both categories) or `crit_weight_g` (infrared).
- Add coverage that `crit_dimensions_ok` and `crit_ball_zone_ok` store as
  `value_bool` and evaluate pass/fail via `expected`.

## Out of scope

- **No data migration** — the feature has not been used in a real tournament.
  Any measurements recorded under the old numeric keys remain in the database;
  they simply stop appearing on history pages (same behaviour as the existing
  category-switch guardrail). Demo data is disposable.
- `weight_g` and `voltage_v` remain numeric; no UI/template/model changes.

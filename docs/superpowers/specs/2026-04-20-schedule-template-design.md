# ScheduleTemplate (#19) — design

Per-tournament scheduling defaults: default match duration, default break
between matches, auto-place toggle. Phase-1 MVP only — per-league
overrides (#41) and the auto-placement algorithm (#26) land separately.

Spec reference: [§5.2 ScheduleTemplate](./2026-04-15-rcj-scoreboard-design.md#52-entities).

## Goals

1. Every `core.Tournament` has exactly one `ScheduleTemplate` row,
   created automatically on tournament creation.
2. Template carries the three fields the v1 schedule grid needs:
   `default_match_duration`, `break_between_matches`, `autoplace_enabled`.
3. Defaults match spec §5.2 (25 min / 5 min / `True`) and are expressed
   as module-level constants so later resolvers (#41, #26) can reference
   them without duplicating magic numbers.
4. Admin, factory, and tests cover the model surface and the
   auto-creation path.

## Non-goals

- **Wiring `MatchReferee` to consult the template.** The TODO in
  `soccer/models.py` (referee duration fallback) says "when #19 and #41
  land"; #41 is the natural home for that resolver since it introduces
  the middle hop. This issue deliberately leaves
  `MatchReferee._DEFAULT_EFFECTIVE_DURATION` as the hard-coded 25-minute
  constant.
- **Per-league override** (`LeagueScheduleOverrides`) — tracked in #41.
- **Auto-placement algorithm** — tracked in #26.
- **Inline on `TournamentAdmin`.** `TournamentAdmin` lives in `core/`,
  and `core` must not import from `soccer/` (spec §5.3, mirrored by
  `SoccerStageConfig`'s standalone admin).

## Model

Location: `soccer/models.py`, alongside the referee family (spec §5.2).

```python
_DEFAULT_MATCH_DURATION = datetime.timedelta(minutes=25)
_DEFAULT_BREAK = datetime.timedelta(minutes=5)


class ScheduleTemplate(models.Model):
    tournament = models.OneToOneField(
        "core.Tournament",
        on_delete=models.CASCADE,
        related_name="schedule_template",
    )
    default_match_duration = models.DurationField(default=_DEFAULT_MATCH_DURATION)
    break_between_matches  = models.DurationField(default=_DEFAULT_BREAK)
    autoplace_enabled      = models.BooleanField(default=True)
```

Notes:

- `OneToOne` with `CASCADE` — deleting a tournament takes the template
  with it.
- No `clean()` logic for v1 — there are no cross-field invariants to
  enforce (negative durations are a theoretical concern but the issue
  does not list it as acceptance criteria; leave for a later hardening
  pass if real data shows it matters).
- `_DEFAULT_MATCH_DURATION` is the same 25-minute value that
  `MatchReferee._DEFAULT_EFFECTIVE_DURATION` currently hard-codes. The
  TODO there stays as-is until #41.

## Auto-creation

A `post_save` receiver on `core.Tournament`, registered inline in
`soccer/models.py` (same pattern as the existing `m2m_changed` receiver
at line 1498):

```python
from core.models import Tournament  # already imported elsewhere in file


@receiver(
    post_save,
    sender=Tournament,
    dispatch_uid="soccer.create_schedule_template",
)
def _ensure_schedule_template(sender, instance, created, **kwargs):
    if created:
        ScheduleTemplate.objects.get_or_create(tournament=instance)
```

Design decisions:

- **`created` guard.** Only fires on first save; re-saves are no-ops.
- **`get_or_create`, not `create`.** If a fixture or data-migration
  already materialised the row (e.g. during the back-fill migration
  described below), the signal must not trip the OneToOne unique
  constraint.
- **`dispatch_uid`.** Prevents double-registration if the module is
  imported twice (e.g. under reload in tests).
- **Direct `Tournament` import.** `soccer/models.py` already imports
  from `core.models` (line 11); spec §5.3 forbids the reverse
  direction, so the import is safe and unambiguous. Django's lazy
  string-sender support is spotty, so prefer the concrete class.

## Admin

New `ScheduleTemplateAdmin` registered in `soccer/admin.py`:

- `list_display = ("tournament", "default_match_duration",
  "break_between_matches", "autoplace_enabled")`.
- `list_select_related = ("tournament",)`.
- `search_fields = ("tournament__name",)`.
- `readonly_fields = ("tournament",)` — created by signal, not by admin;
  the FK should not be editable.

Not inlined on `TournamentAdmin` (see Non-goals: `core` cannot import
from `soccer`).

## Factory

`ScheduleTemplateFactory` in `soccer/tests/factories.py`:

```python
class ScheduleTemplateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "soccer.ScheduleTemplate"
        django_get_or_create = ("tournament",)

    tournament = factory.SubFactory(TournamentFactory)
```

`django_get_or_create = ("tournament",)` is the critical piece — without
it, calling `ScheduleTemplateFactory(tournament=t)` collides with the
template the signal already created for `t`.

## Data migration

Back-fill templates for tournaments already in the database when the
new migration is applied. One new migration in `soccer/migrations/`:

1. `CreateModel` for `ScheduleTemplate`.
2. `RunPython` operation that iterates `core.Tournament` rows and calls
   `ScheduleTemplate.objects.get_or_create(tournament=t)` for each.
   Reverse migration is a no-op (`migrations.RunPython.noop`) — the
   template rows vanish with the `DeleteModel` on unapply.

Use the history-aware `apps.get_model("core", "Tournament")` and
`apps.get_model("soccer", "ScheduleTemplate")` inside the function, not
the imported classes.

## Tests

New `soccer/tests/test_schedule_template_models.py`:

1. **Auto-create on tournament creation.** `TournamentFactory()` →
   assert `tournament.schedule_template` exists and carries spec
   defaults (25 min / 5 min / `True`).
2. **Idempotent on re-save.** Saving an existing `Tournament` again
   does not create a second template (`schedule_template` count
   remains 1).
3. **OneToOne uniqueness.** A second
   `ScheduleTemplate.objects.create(tournament=t)` raises
   `IntegrityError`.
4. **Defaults match constants.** A fresh `ScheduleTemplate(tournament=t)`
   (bypassing the factory) picks up the `_DEFAULT_MATCH_DURATION` and
   `_DEFAULT_BREAK` module constants. Regression guard against anyone
   changing one without the other.
5. **Factory returns existing template.** `ScheduleTemplateFactory(
   tournament=t)` returns the signal-created row, not a second one.
6. **Cascade delete.** Deleting a tournament deletes its template.

Admin smoke test (`soccer/tests/test_admin.py`): the new admin page
loads for a staff user (mirrors existing admin coverage for
`SoccerStageConfig`).

## Acceptance mapping

| Criterion (issue #19) | Covered by |
| --- | --- |
| `OneToOne` with Tournament, three fields with correct defaults | Model section |
| Signal / `post_save` creates the template automatically | Auto-creation section |
| Admin + factory + tests | Admin, Factory, Tests sections |
| Creating a tournament creates a template; defaults match spec | Test #1 |

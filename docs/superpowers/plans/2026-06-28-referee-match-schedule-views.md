# Referee Match Schedule Views Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Let a referee see the matches assigned to them — a public per-referee schedule page (catigoal-style) and an after-login "my matches" surface — backed by a new `Referee → User` link.

**Architecture:** Add an optional `Referee.user` FK (one account per tournament). A shared partition helper turns a referee's `MatchReferee` rows into upcoming / unscheduled / past buckets. Three thin views render those buckets through one shared row partial: a public id-based view, a per-tournament "my matches" view auto-resolved from the logged-in user, and a "Your upcoming matches" section on the home page. Everything here is **read-only**; per-match result-entry permissions are deferred to a separate Spec #2.

**Tech Stack:** Django 6 (class-based views), pytest + factory_boy, Bootstrap-flavored templates, `uv` for tooling.

## Global Constraints

- **Package manager is `uv`** — run everything via `uv run …` (e.g. `uv run pytest`, `uv run python manage.py …`). Never Poetry/pip.
- **Read-only scope.** Do NOT touch `can_enter_results`, `can_edit_tournament`, or the Editor/Host mixins. No result entry from these views.
- **Lookup is via the FK**, never by comparing emails at request time. Email is only the Host's find-or-create input.
- **Public URL is id-based:** `/t/<slug>/referees/<id>/matches/`. No `?name=` query.
- **Public gating = `PublicOrMemberMixin`** (public tournament → anyone; private → 404 for non-members), matching the rest of the referee surface.
- **"Upcoming" = `Match.Status.SCHEDULED`.** Terminal statuses (`COMPLETED`, `FORFEITED`, `CANCELLED`, `WITHDRAWN_FORFEIT`) are "past". A SCHEDULED match with `scheduled_start is None` is "unscheduled".
- **Conventional Commits** for every commit. No AI attribution anywhere.
- Email normalization is `strip().lower()`, mirroring `core/auth_views.py::_normalise_email` and `User.save()`.
- New-user creation uses `User.objects.create_user(email=…)` (sets an unusable password), mirroring the login flow.

---

### Task 1: Add `Referee.user` FK + migration

**Files:**
- Modify: `soccer/models.py` (the `Referee` model, ~:1135–1187)
- Create: `soccer/migrations/00NN_referee_user.py` (generated)
- Test: `soccer/tests/test_referee_user_link.py` (new)

**Interfaces:**
- Produces: `Referee.user` (FK to `settings.AUTH_USER_MODEL`, `null=True`, `blank=True`, `on_delete=SET_NULL`, `related_name="referee_records"`); DB constraint `referee_one_account_per_tournament` over `(tournament, user)` where `user` is not null. Reverse accessor: `user.referee_records`.

- [ ] **Step 1: Write the failing test**

Create `soccer/tests/test_referee_user_link.py`:

```python
"""Referee.user link: nullability, SET_NULL, one-account-per-tournament."""

import pytest
from django.db import IntegrityError, transaction

from core.tests.factories import TournamentFactory, UserFactory
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db


def test_user_defaults_to_null():
    ref = RefereeFactory()
    assert ref.user_id is None


def test_reverse_accessor_lists_referee_records():
    user = UserFactory()
    r1 = RefereeFactory(user=user)
    r2 = RefereeFactory(user=user)  # different tournament (factory makes its own)
    assert set(user.referee_records.values_list("pk", flat=True)) == {r1.pk, r2.pk}


def test_deleting_user_nulls_the_link_not_the_referee():
    user = UserFactory()
    ref = RefereeFactory(user=user)
    user.delete()
    ref.refresh_from_db()
    assert ref.user_id is None
    assert Referee.objects.filter(pk=ref.pk).exists()


def test_one_account_per_tournament_enforced():
    tournament = TournamentFactory()
    user = UserFactory()
    RefereeFactory(tournament=tournament, user=user)
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            RefereeFactory(tournament=tournament, user=user)


def test_many_null_users_allowed_in_one_tournament():
    tournament = TournamentFactory()
    RefereeFactory(tournament=tournament, user=None)
    RefereeFactory(tournament=tournament, user=None)  # must not raise
    assert Referee.objects.filter(tournament=tournament, user__isnull=True).count() == 2
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest soccer/tests/test_referee_user_link.py -v`
Expected: FAIL — `TypeError`/`FieldError` that `Referee` has no `user` field (and migration missing).

- [ ] **Step 3: Add the field + constraint**

In `soccer/models.py`, inside `class Referee`, add the field after `created_at` (the file already imports `from django.conf import settings` and uses `models.Q`):

```python
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="referee_records",
        help_text=(
            "Login account for this referee, used to show them their own "
            "match schedule. Optional; set by linking an email on the form."
        ),
    )
```

Then add a `constraints` list to `Referee.Meta` (it currently has only `ordering`):

```python
        constraints = [
            models.UniqueConstraint(
                fields=["tournament", "user"],
                condition=models.Q(user__isnull=False),
                name="referee_one_account_per_tournament",
            ),
        ]
```

- [ ] **Step 4: Generate the migration**

Run: `uv run python manage.py makemigrations soccer`
Expected: a new migration adding the `user` field and the `referee_one_account_per_tournament` constraint.

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest soccer/tests/test_referee_user_link.py -v`
Expected: PASS (5 passed).

- [ ] **Step 6: Commit**

```bash
git add soccer/models.py soccer/migrations/ soccer/tests/test_referee_user_link.py
git commit -F - <<'EOF'
feat(referee): add optional Referee.user link

Referee records had no link to a login account, so a logged-in user
could not be matched to their own schedule. This adds an optional
Referee.user FK (SET_NULL) with a one-account-per-tournament constraint,
the foundation for the per-referee schedule views.

- Add Referee.user FK (related_name="referee_records")
- Add (tournament, user) unique constraint scoped to non-null users
- Migration + model tests for nullability, SET_NULL, uniqueness
EOF
```

---

### Task 2: Link/create/clear the account via the referee form

**Files:**
- Modify: `core/forms.py` (`RefereeForm`, ~:566–681)
- Modify: `templates/referee/detail.html` (show linked email, host-only)
- Modify: `core/referee_views.py` (`RefereeDetailView.get_context_data`, ~:83 — nothing new needed; `referee.user` is reachable in the template)
- Test: `core/tests/test_referee_form_user_link.py` (new)

**Interfaces:**
- Consumes: `Referee.user` from Task 1.
- Produces: `RefereeForm` accepts an `email` field; `form.save()` sets `self.instance.user` to the resolved/created account (or `None` when blank). The owning views (`RefereeCreateView`/`RefereeUpdateView`) already call `form.save()` inside `transaction.atomic()` — no view change required.

- [ ] **Step 1: Write the failing test**

Create `core/tests/test_referee_form_user_link.py`:

```python
"""RefereeForm email -> Referee.user linking (create / link / clear)."""

import pytest

from core.forms import RefereeForm
from core.tests.factories import TournamentFactory, UserFactory
from django.contrib.auth import get_user_model
from soccer.tests.factories import RefereeFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**over):
    base = {"first_name": "Fabian", "last_name": "Weller", "active": True}
    base.update(over)
    return base


def test_blank_email_leaves_user_null():
    t = TournamentFactory()
    form = RefereeForm(data=_data(), tournament=t)
    assert form.is_valid(), form.errors
    ref = form.save()
    assert ref.user_id is None


def test_new_email_creates_unusable_password_user_and_links():
    t = TournamentFactory()
    form = RefereeForm(data=_data(email="Ref@Example.com"), tournament=t)
    assert form.is_valid(), form.errors
    ref = form.save()
    assert ref.user is not None
    assert ref.user.email == "ref@example.com"  # normalized
    assert not ref.user.has_usable_password()


def test_existing_email_links_without_duplicate_user():
    t = TournamentFactory()
    existing = UserFactory(email="ref@example.com")
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=t)
    assert form.is_valid(), form.errors
    ref = form.save()
    assert ref.user_id == existing.pk
    assert User.objects.filter(email__iexact="ref@example.com").count() == 1


def test_clearing_email_unlinks_on_edit():
    user = UserFactory(email="ref@example.com")
    ref = RefereeFactory(user=user)
    form = RefereeForm(
        data=_data(email=""), tournament=ref.tournament, instance=ref
    )
    assert form.is_valid(), form.errors
    saved = form.save()
    assert saved.user_id is None


def test_duplicate_link_in_same_tournament_is_rejected():
    t = TournamentFactory()
    user = UserFactory(email="ref@example.com")
    RefereeFactory(tournament=t, user=user)
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=t)
    assert not form.is_valid()
    assert "email" in form.errors


def test_initial_email_prefilled_from_linked_user_on_edit():
    user = UserFactory(email="ref@example.com")
    ref = RefereeFactory(user=user)
    form = RefereeForm(tournament=ref.tournament, instance=ref)
    assert form.fields["email"].initial == "ref@example.com"
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest core/tests/test_referee_form_user_link.py -v`
Expected: FAIL — `RefereeForm` has no `email` field (KeyError / unexpected field).

- [ ] **Step 3: Add the email field, prefill, validation, and save wiring**

In `core/forms.py`, add the import near the top (with the other Django imports):

```python
from django.contrib.auth import get_user_model
```

In `RefereeForm`, declare the field alongside `leagues`:

```python
    email = forms.EmailField(
        required=False,
        label="Login email",
        help_text=(
            "Optional. Links this referee to a login account so they can "
            "see their own schedule. Leave blank to keep them unlinked."
        ),
    )
```

At the end of `__init__` (after the existing `leagues` initial block), prefill the email on edit:

```python
        if self.instance.pk is not None and self.instance.user_id is not None:
            self.fields["email"].initial = self.instance.user.email
```

Add a `clean_email` method (runs before the existing `clean()`; `self._tournament` is set in `__init__`):

```python
    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        self._linked_user = None
        if email:
            User = get_user_model()
            existing = User.objects.filter(email__iexact=email).first()
            if existing is not None:
                clash = (
                    Referee.objects.filter(
                        tournament=self._tournament, user=existing
                    )
                    .exclude(pk=self.instance.pk or 0)
                    .exists()
                )
                if clash:
                    raise forms.ValidationError(
                        "That account is already linked to another referee "
                        "in this tournament."
                    )
                self._linked_user = existing
        return email
```

Override `save()` (place it just before `sync_eligibility`):

```python
    def save(self, commit=True):
        email = self.cleaned_data.get("email", "")
        if not email:
            self.instance.user = None
        else:
            User = get_user_model()
            user = self._linked_user or User.objects.filter(
                email__iexact=email
            ).first()
            if user is None:
                user = User.objects.create_user(email=email)
            self.instance.user = user
        return super().save(commit=commit)
```

- [ ] **Step 4: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_referee_form_user_link.py -v`
Expected: PASS (6 passed).

- [ ] **Step 5: Show the linked account on the detail page (host-only)**

In `templates/referee/detail.html`, after the "Eligible leagues" paragraph (the `</p>` on line ~22), add:

```html
{% if can_edit and referee.user %}<p class="text-muted">Login account: <code>{{ referee.user.email }}</code></p>{% endif %}
```

- [ ] **Step 6: Run the existing referee form/view suites to confirm no regression**

Run: `uv run pytest core/tests/test_referee_forms.py core/tests/test_referee_views.py -v`
Expected: PASS (the form's existing fields/behavior unchanged; new optional field defaults to blank).

- [ ] **Step 7: Commit**

```bash
git add core/forms.py templates/referee/detail.html core/tests/test_referee_form_user_link.py
git commit -F - <<'EOF'
feat(referee): link a login account to a referee via the form

Hosts had no way to associate a referee with a login account, which the
per-referee schedule needs. This adds an optional email field to
RefereeForm that find-or-creates a User (unusable password, mirroring the
magic-link flow) and stores it on Referee.user; blank clears the link.

- Add email field with prefill-on-edit and (tournament, user) clash check
- Resolve/create the account in save(), inside the view's existing atomic
- Show the linked account email on the host-only detail page
EOF
```

---

### Task 3: Shared partition helper + public per-referee schedule view

**Files:**
- Create: `core/schedule.py`
- Create: `templates/referee/_match_rows.html`
- Create: `templates/referee/matches.html`
- Modify: `core/referee_views.py` (add `RefereeMatchesView`)
- Modify: `core/tournament_urls.py` (add `referee_matches` route, ~:254)
- Modify: `templates/referee/detail.html` (add "View schedule" link)
- Test: `core/tests/test_referee_schedule.py` (new)

**Interfaces:**
- Consumes: `Referee.user` (Task 1), `MatchReferee` (`referee.match_assignments`, `.match`, `.role`).
- Produces:
  - `core.schedule.referee_assignments_qs(referee_ids)` → `MatchReferee` queryset with `select_related` for match/teams/venue/league/referee.
  - `core.schedule.partition_assignments(assignments)` → `(upcoming, unscheduled, past)` lists of `MatchReferee`, sorted (upcoming by start asc; past by start desc, null-start last).
  - URL name `tournament:referee_matches` (kwargs `slug`, `pk`).

- [ ] **Step 1: Write the failing test**

Create `core/tests/test_referee_schedule.py`:

```python
"""Public per-referee schedule view + partition helper."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse
from django.utils import timezone as dj_timezone

from core.schedule import partition_assignments, referee_assignments_qs
from core.tests.factories import TournamentFactory
from soccer.models import Match
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
)

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _at(y, mo, d, h=12):
    return datetime.datetime(y, mo, d, h, tzinfo=TZ)


def _matches_url(t, referee):
    return reverse(
        "tournament:referee_matches", kwargs={"slug": t.slug, "pk": referee.pk}
    )


def test_partition_splits_and_orders():
    ref = RefereeFactory()
    later = MatchRefereeFactory(
        referee=ref, match__scheduled_start=_at(2027, 1, 2)
    )
    sooner = MatchRefereeFactory(
        referee=ref, match__scheduled_start=_at(2027, 1, 1)
    )
    unscheduled = MatchRefereeFactory(
        referee=ref, match__scheduled_start=None
    )
    done = MatchRefereeFactory(
        referee=ref,
        match__scheduled_start=_at(2025, 1, 1),
        match__status=Match.Status.COMPLETED,
    )
    qs = referee_assignments_qs([ref.pk])
    upcoming, unsch, past = partition_assignments(qs)
    assert [a.pk for a in upcoming] == [sooner.pk, later.pk]
    assert [a.pk for a in unsch] == [unscheduled.pk]
    assert [a.pk for a in past] == [done.pk]


def test_public_view_visible_for_public_tournament_to_anon(client):
    t = TournamentFactory(is_public=True)
    ref = RefereeFactory(tournament=t)
    MatchRefereeFactory(referee=ref, match__scheduled_start=_at(2027, 5, 1))
    resp = client.get(_matches_url(t, ref))
    assert resp.status_code == 200
    assert ref.last_name.encode() in resp.content


def test_public_view_404_for_private_tournament_to_anon(client):
    t = TournamentFactory(is_public=False)
    ref = RefereeFactory(tournament=t)
    resp = client.get(_matches_url(t, ref))
    assert resp.status_code == 404


def test_referee_pk_scoped_to_tournament_slug(client):
    public = TournamentFactory(is_public=True)
    other = TournamentFactory(is_public=True)
    ref = RefereeFactory(tournament=other)
    # ref belongs to `other`, requested under `public`'s slug -> 404
    resp = client.get(_matches_url(public, ref))
    assert resp.status_code == 404
```

Note: `MatchRefereeFactory` builds availability/eligibility so the
`MatchReferee.clean()` invariants pass — see `soccer/tests/factories.py`.
For the COMPLETED assignment, the factory creates the row before the
status matters; if `clean()` rejects past/completed matches, create the
`MatchReferee` first and flip `match.status` via `Match.objects.filter(
pk=...).update(status=...)` to bypass validation in the test.

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest core/tests/test_referee_schedule.py -v`
Expected: FAIL — `ModuleNotFoundError: core.schedule` / `NoReverseMatch` for `referee_matches`.

- [ ] **Step 3: Write the partition helper**

Create `core/schedule.py`:

```python
"""Shared helpers turning a referee's match assignments into display
buckets (upcoming / unscheduled / past). Used by the public per-referee
schedule view, the per-tournament "my matches" view, and the home-page
"your upcoming matches" section.
"""

from soccer.models import Match, MatchReferee

_TERMINAL_STATUSES = frozenset(
    {
        Match.Status.COMPLETED,
        Match.Status.FORFEITED,
        Match.Status.CANCELLED,
        Match.Status.WITHDRAWN_FORFEIT,
    }
)


def referee_assignments_qs(referee_ids):
    """MatchReferee rows for the given referees, joined for display."""
    return MatchReferee.objects.filter(referee_id__in=referee_ids).select_related(
        "match",
        "match__venue",
        "match__home_team",
        "match__away_team",
        "match__stage",
        "match__stage__league",
        "referee",
        "referee__tournament",
    )


def partition_assignments(assignments):
    """Split MatchReferee rows into (upcoming, unscheduled, past).

    Upcoming = SCHEDULED with a start, ordered soonest-first.
    Unscheduled = SCHEDULED without a start.
    Past = terminal statuses, ordered most-recent-first (null start last).
    """
    upcoming, unscheduled, past = [], [], []
    for a in assignments:
        match = a.match
        if match.status in _TERMINAL_STATUSES:
            past.append(a)
        elif match.scheduled_start is None:
            unscheduled.append(a)
        else:
            upcoming.append(a)
    upcoming.sort(key=lambda a: a.match.scheduled_start)
    # None starts sort last in the most-recent-first past list.
    past.sort(
        key=lambda a: (a.match.scheduled_start is not None, a.match.scheduled_start),
        reverse=True,
    )
    return upcoming, unscheduled, past
```

- [ ] **Step 4: Write the view**

In `core/referee_views.py`, add the import at the top:

```python
from core.schedule import partition_assignments, referee_assignments_qs
```

Add the view (after `RefereeDetailView`):

```python
class RefereeMatchesView(PublicOrMemberMixin, _RefereeScopedMixin, TemplateView):
    """Public per-referee schedule: that referee's upcoming + past matches.

    Read-only and gated by PublicOrMemberMixin, so it is visible to anyone
    for a public tournament and 404s for private tournaments to non-members,
    matching the rest of the referee surface.
    """

    template_name = "referee/matches.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.get_referee()
        upcoming, unscheduled, past = partition_assignments(
            referee_assignments_qs([referee.pk])
        )
        ctx["tournament"] = self.tournament
        ctx["referee"] = referee
        ctx["schedule_title"] = f"{referee.first_name} {referee.last_name}"
        ctx["upcoming"] = upcoming
        ctx["unscheduled"] = unscheduled
        ctx["past"] = past
        return ctx
```

- [ ] **Step 5: Wire the URL**

In `core/tournament_urls.py`, add inside the Referees block (after the `referee_detail` path, ~:254):

```python
    path(
        "referees/<int:pk>/matches/",
        referee_views.RefereeMatchesView.as_view(),
        name="referee_matches",
    ),
```

- [ ] **Step 6: Create the templates**

Create `templates/referee/_match_rows.html` (shared row partial; expects `assignments` and `tournament` in context):

```html
{% load tz %}
<table class="table table-sm align-middle">
  <thead>
    <tr>
      <th scope="col">When</th>
      <th scope="col">Match</th>
      <th scope="col">League</th>
      <th scope="col">Venue</th>
      <th scope="col">Role</th>
      <th scope="col">Status</th>
    </tr>
  </thead>
  <tbody>
    {% timezone tournament.timezone %}
    {% for a in assignments %}
      <tr>
        <td class="mono">
          {% if a.match.scheduled_start %}{{ a.match.scheduled_start|date:"Y-m-d H:i" }}{% else %}<span class="text-muted">—</span>{% endif %}
        </td>
        <td>
          {{ a.match.home_team|default:a.match.home_placeholder|default:"TBD" }}
          vs
          {{ a.match.away_team|default:a.match.away_placeholder|default:"TBD" }}
          <span class="mono text-muted" style="margin-left:6px">{{ a.match.code }}</span>
        </td>
        <td><code>{{ a.match.stage.league.abbrev }}</code></td>
        <td>{{ a.match.venue.short_name|default:a.match.venue.name|default:"—" }}</td>
        <td>{{ a.get_role_display }}</td>
        <td>{{ a.match.get_status_display }}</td>
      </tr>
    {% endfor %}
    {% endtimezone %}
  </tbody>
</table>
```

Create `templates/referee/matches.html`:

```html
{% extends "tournament/_base_tournament.html" %}
{% block tournament_content %}
{% include "_back_link.html" %}
<h2 class="h4 mb-3">Schedule · {{ schedule_title }}</h2>

<h3 class="h5 mb-2">Upcoming</h3>
{% if upcoming %}
  {% include "referee/_match_rows.html" with assignments=upcoming %}
{% else %}
  <p class="text-muted">No upcoming matches.</p>
{% endif %}

{% if unscheduled %}
  <h3 class="h5 mt-4 mb-2">Unscheduled</h3>
  {% include "referee/_match_rows.html" with assignments=unscheduled %}
{% endif %}

{% if past %}
  <details class="mt-4">
    <summary class="h5">Past matches ({{ past|length }})</summary>
    {% include "referee/_match_rows.html" with assignments=past %}
  </details>
{% endif %}
{% endblock %}
```

- [ ] **Step 7: Add a "View schedule" link on the detail page**

In `templates/referee/detail.html`, inside the `{% block tournament_actions %}` (after the host-only Edit/Delete block, before `{% endblock %}` on line ~11), add a link visible to everyone:

```html
  <a class="btn btn-outline-secondary btn-sm"
     href="{% url 'tournament:referee_matches' slug=tournament.slug pk=referee.pk %}">View schedule</a>
```

- [ ] **Step 8: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_referee_schedule.py -v`
Expected: PASS (4 passed).

- [ ] **Step 9: Commit**

```bash
git add core/schedule.py core/referee_views.py core/tournament_urls.py \
  templates/referee/matches.html templates/referee/_match_rows.html \
  templates/referee/detail.html core/tests/test_referee_schedule.py
git commit -F - <<'EOF'
feat(referee): public per-referee match schedule view

Referees had no page listing the matches assigned to them. This adds a
catigoal-style public view at /t/<slug>/referees/<id>/matches/, gated by
PublicOrMemberMixin, backed by a shared helper that partitions a
referee's assignments into upcoming / unscheduled / past buckets.

- Add core.schedule.referee_assignments_qs + partition_assignments
- Add RefereeMatchesView + referee_matches URL (id-based, read-only)
- Add matches.html + shared _match_rows.html partial; link from detail
EOF
```

---

### Task 4: Per-tournament "My matches" view + sidebar link

**Files:**
- Modify: `core/referee_views.py` (add `MyMatchesView`)
- Modify: `core/tournament_urls.py` (add `my_matches` route)
- Modify: `core/context_processors.py` (`nav()` — expose `nav_my_matches_url`)
- Modify: the sidebar template that renders nav links (located in Step 5)
- Test: `core/tests/test_my_matches.py` (new)

**Interfaces:**
- Consumes: `Referee.user`, `partition_assignments`, `referee_assignments_qs`.
- Produces: URL name `tournament:my_matches` (kwarg `slug`); context var `nav_my_matches_url` (string or `None`).

- [ ] **Step 1: Write the failing test**

Create `core/tests/test_my_matches.py`:

```python
"""Per-tournament 'my matches' view auto-resolved from the logged-in user."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import TournamentFactory, UserFactory
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _url(t):
    return reverse("tournament:my_matches", kwargs={"slug": t.slug})


def test_resolves_to_logged_in_users_referee(client):
    t = TournamentFactory(is_public=True)
    user = UserFactory()
    ref = RefereeFactory(tournament=t, user=user)
    MatchRefereeFactory(
        referee=ref,
        match__scheduled_start=datetime.datetime(2027, 3, 1, 12, tzinfo=TZ),
    )
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 200
    assert ref.last_name.encode() in resp.content


def test_anonymous_redirected_to_login(client):
    t = TournamentFactory(is_public=True)
    resp = client.get(_url(t))
    assert resp.status_code in (302, 301)
    assert "/accounts/login" in resp.headers["Location"]


def test_logged_in_non_referee_gets_404(client):
    t = TournamentFactory(is_public=True)
    user = UserFactory()
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 404


def test_referee_with_no_matches_sees_empty_state(client):
    t = TournamentFactory(is_public=True)
    user = UserFactory()
    RefereeFactory(tournament=t, user=user)
    client.force_login(user)
    resp = client.get(_url(t))
    assert resp.status_code == 200
    assert b"No upcoming matches" in resp.content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest core/tests/test_my_matches.py -v`
Expected: FAIL — `NoReverseMatch` for `my_matches`.

- [ ] **Step 3: Write the view**

In `core/referee_views.py`, add the import:

```python
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import Http404
```

Add the view:

```python
class MyMatchesView(LoginRequiredMixin, PublicOrMemberMixin, TemplateView):
    """The logged-in user's own schedule in THIS tournament.

    Auto-resolves the Referee record linked to request.user within the
    tournament (404 if they are not a referee here), so a referee need not
    know their own id. Read-only.
    """

    template_name = "referee/matches.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        referee = self.tournament.referees.filter(user=self.request.user).first()
        if referee is None:
            raise Http404("You are not a referee in this tournament.")
        upcoming, unscheduled, past = partition_assignments(
            referee_assignments_qs([referee.pk])
        )
        ctx["tournament"] = self.tournament
        ctx["referee"] = referee
        ctx["schedule_title"] = "My matches"
        ctx["upcoming"] = upcoming
        ctx["unscheduled"] = unscheduled
        ctx["past"] = past
        return ctx
```

Note: `LoginRequiredMixin` must precede `PublicOrMemberMixin` so anonymous
users redirect to login rather than getting a visibility 404.

- [ ] **Step 4: Wire the URL**

In `core/tournament_urls.py`, add (near the Referees block, e.g. right after `referee_matches`):

```python
    path(
        "my-matches/",
        referee_views.MyMatchesView.as_view(),
        name="my_matches",
    ),
```

- [ ] **Step 5: Expose the sidebar link**

Locate the nav template and the `nav()` context processor:

Run: `grep -n "nav_can_enter_results\|nav_tournament_leagues" core/context_processors.py templates -r`

In `core/context_processors.py`, inside `nav()` where `current_tournament_slug` is known and the user is authenticated, add (resolve the slug-scoped referee link only when the user is a referee in the current tournament):

```python
    nav_my_matches_url = None
    if request.user.is_authenticated and current_tournament_slug:
        from soccer.models import Referee

        is_ref = Referee.objects.filter(
            tournament__slug=current_tournament_slug, user=request.user
        ).exists()
        if is_ref:
            from django.urls import reverse

            nav_my_matches_url = reverse(
                "tournament:my_matches", kwargs={"slug": current_tournament_slug}
            )
    ctx["nav_my_matches_url"] = nav_my_matches_url
```

(Adapt `ctx[...]` to however `nav()` returns its dict — match the existing
return style in that function.)

In the sidebar template (the one rendering `nav_can_enter_results`, found by
the grep above), add near the other tournament-scoped links:

```html
{% if nav_my_matches_url %}
  <a class="nav-link" href="{{ nav_my_matches_url }}">My matches</a>
{% endif %}
```

- [ ] **Step 6: Write a context-processor test**

Append to `core/tests/test_my_matches.py`:

```python
def test_sidebar_link_present_only_for_referees(client):
    t = TournamentFactory(is_public=True)
    dash = reverse("tournament:dashboard", kwargs={"slug": t.slug})

    non_ref = UserFactory()
    client.force_login(non_ref)
    assert b"My matches" not in client.get(dash).content

    ref_user = UserFactory()
    RefereeFactory(tournament=t, user=ref_user)
    client.force_login(ref_user)
    assert b"My matches" in client.get(dash).content
```

- [ ] **Step 7: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_my_matches.py -v`
Expected: PASS (5 passed).

- [ ] **Step 8: Run the nav/sidebar suites for regressions**

Run: `uv run pytest core/tests/test_nav.py core/tests/test_sidebar.py core/tests/test_sidebar_links.py -v`
Expected: PASS.

- [ ] **Step 9: Commit**

```bash
git add core/referee_views.py core/tournament_urls.py \
  core/context_processors.py templates core/tests/test_my_matches.py
git commit -F - <<'EOF'
feat(referee): per-tournament "my matches" view + sidebar link

A logged-in referee had no quick path to their own schedule. This adds
/t/<slug>/my-matches/, auto-resolving the Referee linked to the current
user (404 if they are not a referee here), plus a sidebar link shown only
to referees of the current tournament.

- Add MyMatchesView (LoginRequired + PublicOrMember), reusing the
  partition helper and matches.html template
- Expose nav_my_matches_url from the nav() context processor
- Render the "My matches" sidebar link conditionally
EOF
```

---

### Task 5: Home-page "Your upcoming matches" section

**Files:**
- Modify: `core/tournament_views.py` (`HomeView.get_context_data`, ~:50)
- Modify: `templates/home.html`
- Test: `core/tests/test_home_my_matches.py` (new)

**Interfaces:**
- Consumes: `Referee.user`, `referee_assignments_qs`, `partition_assignments`.
- Produces: `HomeView` context var `my_upcoming` (list of `MatchReferee`, cross-tournament, soonest-first; empty/absent when none).

- [ ] **Step 1: Write the failing test**

Create `core/tests/test_home_my_matches.py`:

```python
"""Home page 'Your upcoming matches' section (cross-tournament)."""

import datetime
import zoneinfo

import pytest
from django.urls import reverse

from core.tests.factories import UserFactory
from soccer.tests.factories import MatchRefereeFactory, RefereeFactory

pytestmark = pytest.mark.django_db

TZ = zoneinfo.ZoneInfo("UTC")


def _home():
    return reverse("core:home")


def test_section_hidden_for_user_without_referee_records(client):
    client.force_login(UserFactory())
    resp = client.get(_home())
    assert b"Your upcoming matches" not in resp.content


def test_section_shows_upcoming_across_tournaments(client):
    user = UserFactory()
    ref_a = RefereeFactory(user=user)
    ref_b = RefereeFactory(user=user)  # different tournament
    MatchRefereeFactory(
        referee=ref_a,
        match__scheduled_start=datetime.datetime(2027, 2, 1, 9, tzinfo=TZ),
    )
    MatchRefereeFactory(
        referee=ref_b,
        match__scheduled_start=datetime.datetime(2027, 1, 1, 9, tzinfo=TZ),
    )
    client.force_login(user)
    resp = client.get(_home())
    assert resp.status_code == 200
    assert b"Your upcoming matches" in resp.content


def test_section_hidden_when_referee_but_no_upcoming(client):
    user = UserFactory()
    RefereeFactory(user=user)  # linked, but no assignments
    client.force_login(user)
    resp = client.get(_home())
    assert b"Your upcoming matches" not in resp.content
```

- [ ] **Step 2: Run test to verify it fails**

Run: `uv run pytest core/tests/test_home_my_matches.py -v`
Expected: FAIL — `b"Your upcoming matches"` absent (context/template not added).

- [ ] **Step 3: Add context to HomeView**

In `core/tournament_views.py`, add at the top of the module (with the other imports):

```python
from core.schedule import partition_assignments, referee_assignments_qs
```

In `HomeView.get_context_data`, before `return ctx`:

```python
        my_upcoming = []
        if user.is_authenticated:
            referee_ids = list(user.referee_records.values_list("pk", flat=True))
            if referee_ids:
                upcoming, _unscheduled, _past = partition_assignments(
                    referee_assignments_qs(referee_ids)
                )
                my_upcoming = upcoming
        ctx["my_upcoming"] = my_upcoming
```

(`user` is already bound earlier in the method.)

- [ ] **Step 4: Render the section in home.html**

In `templates/home.html`, immediately after the `{% if request.user.is_authenticated %}` on line 40, insert the section so it sits above the Tournaments panel:

```html
  {% if my_upcoming %}
    <div class="panel">
      <div class="panel-head">
        <div class="panel-title">Your upcoming matches <span class="muted">· {{ my_upcoming|length }}</span></div>
      </div>
      <table class="table table-sm table-borderless" aria-label="Your upcoming matches">
        <thead>
          <tr><th>When</th><th>Tournament</th><th>Match</th><th>Role</th></tr>
        </thead>
        <tbody>
          {% for a in my_upcoming %}
            <tr>
              <td class="mono">{{ a.match.scheduled_start|date:"Y-m-d H:i" }}</td>
              <td>
                <a href="{% url 'tournament:my_matches' slug=a.referee.tournament.slug %}"
                   style="color:var(--ink);font-weight:500;text-decoration:none">{{ a.referee.tournament.name }}</a>
              </td>
              <td>
                {{ a.match.home_team|default:a.match.home_placeholder|default:"TBD" }}
                vs
                {{ a.match.away_team|default:a.match.away_placeholder|default:"TBD" }}
              </td>
              <td>{{ a.get_role_display }}</td>
            </tr>
          {% endfor %}
        </tbody>
      </table>
    </div>
  {% endif %}
```

- [ ] **Step 5: Run tests to verify they pass**

Run: `uv run pytest core/tests/test_home_my_matches.py -v`
Expected: PASS (3 passed).

- [ ] **Step 6: Run the full referee + home related suites**

Run: `uv run pytest core/tests/test_referee_user_link.py core/tests/test_referee_form_user_link.py core/tests/test_referee_schedule.py core/tests/test_my_matches.py core/tests/test_home_my_matches.py soccer/tests/test_referee_user_link.py -v`
Expected: PASS (all green).

- [ ] **Step 7: Commit**

```bash
git add core/tournament_views.py templates/home.html core/tests/test_home_my_matches.py
git commit -F - <<'EOF'
feat(referee): show "your upcoming matches" on the home page

A referee logging in landed on a generic tournament list with no sign of
their assignments. This adds a cross-tournament "Your upcoming matches"
section at the top of the home page, shown only when the user is linked to
referee records with upcoming matches, each row linking to that
tournament's my-matches view.

- Add my_upcoming context to HomeView via the shared partition helper
- Render the section above the Tournaments panel in home.html
EOF
```

---

## Self-Review

**Spec coverage:**
- §3 data model (Referee.user FK + constraint) → Task 1. ✓
- §4 association via email find-or-create + detail display → Task 2. ✓
- §5 public id-based view, PublicOrMember gating, upcoming/past → Task 3. ✓
- §6 home "Your upcoming matches" → Task 5; per-tournament "My matches" auto-resolved + sidebar → Task 4. ✓
- §7 row fields (when/match/league/venue/role/status) → Task 3 partial, reused by Tasks 4–5. ✓
- §2 "upcoming = not finished", unscheduled grouping, past collapsed → `core.schedule` (Task 3) + `matches.html` `<details>`. ✓
- §8 out-of-scope (no permission changes) → honored; no task touches `can_enter_results`. ✓
- §9 testing → each task ships its own pytest module. ✓

**Placeholder scan:** No TBD/TODO/"handle edge cases". Two grep-then-edit steps (Task 4 Step 5 sidebar template, Task 5 anchor) are explicit locate-then-insert actions with the exact snippet to add, because the sidebar template filename isn't pinned in this plan — acceptable as a concrete action, not a vague placeholder.

**Type consistency:** `referee_assignments_qs(referee_ids)` and `partition_assignments(assignments) -> (upcoming, unscheduled, past)` are used identically in Tasks 3, 4, 5. `Referee.user` / `user.referee_records` consistent across Tasks 1–5. URL names `tournament:referee_matches` and `tournament:my_matches` consistent between view, urls, templates, and tests.

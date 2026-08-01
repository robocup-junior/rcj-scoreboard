"""HTML class-based views for League + Stage CRUD.

Mutating views use ``HostRequiredMixin``; read views use
``PublicOrMemberMixin``. Each league-specific view composes
``_LeagueScopedMixin`` to resolve ``self.get_league()`` from the
``<abbrev>`` URL kwarg.
"""

import json
from dataclasses import dataclass

from django.db import IntegrityError, transaction
from django.db.models import Exists, F, Max, OuterRef, ProtectedError, RestrictedError
from django.http import Http404, HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, DeleteView, UpdateView

from core.forms import LeagueForm, StageForm
from core.mixins import HostRequiredMixin, PublicOrMemberMixin, _LeagueScopedMixin
from core.models import League, Stage, StageEntry, StageRound, Tournament
from core.scopes import can_edit_tournament
from rescue.league_provisioning import provision_default_stages
from soccer.advance_views import _advance_state

#: How many upcoming matches the league-detail "Up next" panel shows.
UPCOMING_MATCHES_LIMIT = 6


@dataclass
class _FixtureSummary:
    match_count: int
    round_count: int | None
    #: Reported non-bye matches (completed / forfeited / withdrawn-forfeit).
    #: Mirrors the numerator of the Progress page's "X of Y reported"
    #: header (soccer/run_state.py:_match_counts) so the league-detail
    #: row stays in lock-step with the dedicated Progress view.
    reported_count: int = 0
    #: Scheduled non-bye matches still awaiting a result. Mirrors
    #: ``StageRunState.blocking_count`` -- cancelled matches are
    #: deliberately excluded (hosts closed those out on purpose).
    outstanding_count: int = 0


def _summarise_one(stage, *, match_rows, stage_round_count) -> _FixtureSummary | None:
    """Build a ``_FixtureSummary`` from pre-fetched in-memory data for one
    stage.

    ``match_rows`` is a list of dicts with keys ``code``, ``group``,
    ``home_team_id``, ``away_team_id``, ``status``, ``is_bye``.
    ``stage_round_count`` is the count of ``StageRound`` rows already
    tallied for this stage.

    Returns ``None`` when ``match_rows`` is empty (zero-match
    short-circuit mirrors the old per-stage helper).
    """
    from soccer.models import (
        STAGE_TYPE_ROUND_ROBIN,
        STAGE_TYPE_SINGLE_ELIM,
        STAGE_TYPE_SWISS,
        Match,
    )

    match_count = len(match_rows)
    if match_count == 0:
        return None

    # Mirror soccer.run_state._match_counts exactly: byes excluded
    # entirely (administrative, not playable); cancelled excluded from
    # both reported and outstanding (hosts closed them out on purpose).
    # Reported = COMPLETED / FORFEITED / WITHDRAWN_FORFEIT.
    # Outstanding = SCHEDULED only.
    reported_count = 0
    outstanding_count = 0
    _REPORTED_STATUSES = (
        Match.Status.COMPLETED,
        Match.Status.FORFEITED,
        Match.Status.WITHDRAWN_FORFEIT,
    )
    for row in match_rows:
        if row.get("is_bye"):
            continue
        s = row.get("status")
        if s in _REPORTED_STATUSES:
            reported_count += 1
        elif s == Match.Status.SCHEDULED:
            outstanding_count += 1

    round_count: int | None = None

    if stage.stage_type == STAGE_TYPE_SWISS:
        round_count = stage_round_count
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        buckets: set[str] = set()
        for row in match_rows:
            code = row.get("code")
            if not code or ":" not in code:
                continue
            # Split on the FIRST colon — code_prefix is always
            # "{abbrev}#{order}:", so the remainder is the label
            # (possibly with another ":" inside, e.g. "R16:1").
            _, _, label = code.partition(":")
            if label.startswith("QF"):
                buckets.add("QF")
            elif label.startswith("SF"):
                buckets.add("SF")
            elif label.startswith("R") and ":" in label:
                # "R16:3" / "R32:5": one bucket per round size.
                buckets.add(label.split(":", 1)[0])
            else:
                buckets.add(label)  # "F", "3RD"
        if buckets:
            round_count = len(buckets)
    elif stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        # Derive per-group participant sizes from Match rows so the
        # count reflects what was actually generated, not the
        # current (possibly withdrawn-since) StageEntry list. Round
        # count is derived the same way: we infer the number of legs
        # from total_matches / (groups * C(n, 2)) rather than reading
        # the mutable `soccer_config.rr_legs`, so a post-freeze config
        # edit cannot retroactively shift the displayed round count.
        group_teams: dict[int | None, set[int]] = {}
        for row in match_rows:
            h, a = row["home_team_id"], row["away_team_id"]
            if h is None or a is None:
                continue
            teams = group_teams.setdefault(row["group"], set())
            teams.add(h)
            teams.add(a)
        sizes = {g: len(ts) for g, ts in group_teams.items()}
        if sizes and len(set(sizes.values())) == 1:
            n = next(iter(sizes.values()))
            if n >= 2:
                groups_count = len(sizes)
                matches_per_group = n * (n - 1) // 2  # C(n, 2)
                expected_single_leg_total = groups_count * matches_per_group
                if expected_single_leg_total > 0:
                    ratio, remainder = divmod(match_count, expected_single_leg_total)
                    # Only accept clean 1 or 2 legs; anything else
                    # means the data doesn't match either Berger shape
                    # we support, so leave round_count at None.
                    if remainder == 0 and ratio in (1, 2):
                        rr_legs_observed = ratio
                        rounds_per_leg = n if n % 2 else n - 1
                        round_count = rr_legs_observed * rounds_per_leg

    return _FixtureSummary(
        match_count=match_count,
        round_count=round_count,
        reported_count=reported_count,
        outstanding_count=outstanding_count,
    )


def _fixture_summaries_for_league(league, stages) -> dict[int, _FixtureSummary]:
    """Return ``{stage_id: _FixtureSummary}`` for every stage with matches.

    Fetches at most two DB queries regardless of stage count: one for
    all ``Match`` rows in the league, one for all ``StageRound`` rows.
    Stages without matches are absent from the returned dict (callers
    use ``.get()`` so missing == no fixtures).
    """
    from collections import defaultdict

    from soccer.models import Match

    stage_by_id = {s.id: s for s in stages}

    match_rows_by_stage: dict[int, list[dict]] = defaultdict(list)
    for row in Match.objects.filter(stage__league=league).values(
        "stage_id", "code", "group", "home_team_id", "away_team_id", "status", "is_bye"
    ):
        match_rows_by_stage[row["stage_id"]].append(row)

    stage_round_count_by_stage: dict[int, int] = defaultdict(int)
    for row in StageRound.objects.filter(stage__league=league).values("stage_id"):
        stage_round_count_by_stage[row["stage_id"]] += 1

    summaries: dict[int, _FixtureSummary] = {}
    for stage_id, rows in match_rows_by_stage.items():
        stage = stage_by_id.get(stage_id)
        if stage is None:
            # Stage was filtered out of ``stages`` before we got here;
            # skip rather than build a summary for an un-rendered row.
            continue
        summary = _summarise_one(
            stage,
            match_rows=rows,
            stage_round_count=stage_round_count_by_stage.get(stage_id, 0),
        )
        if summary is not None:
            summaries[stage_id] = summary
    return summaries


class LeagueListView(PublicOrMemberMixin, ListView):
    """Reorderable list of leagues in a tournament.

    Read-gated: visible to anyone who can see the tournament (public +
    members). Drag-drop reorder chrome and create/edit/delete buttons
    are template-gated on ``can_edit``.
    """

    template_name = "league/list.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return self.tournament.leagues.order_by("order", "name")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["can_edit"] = can_edit_tournament(self.request.user, self.tournament)
        return ctx


class LeagueCreateView(HostRequiredMixin, CreateView):
    """Create a new league. Host-only (site/region admins pass via HostRequiredMixin).

    The ``tournament`` FK and ``order`` field are set in form_valid:
    tournament from the URL, order auto-appended as max(existing)+1.
    Race handling mirrors TournamentCreateView — concurrent inserts
    that both pass validate_unique but collide at the DB layer surface
    as a form-level error rather than a 500.
    """

    form_class = LeagueForm
    template_name = "league/form.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["form_title"] = "New league"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        form.instance.tournament = self.tournament
        try:
            with transaction.atomic():
                # Lock the tournament row so two concurrent POSTs
                # cannot both read the same Max("order") and collide
                # on core_league_tournament_order_uniq. select_for_update
                # serialises them at the row-level; the second waits
                # until the first commits, then reads the new max.
                Tournament.objects.select_for_update().filter(pk=self.tournament.pk).get()
                current_max = self.tournament.leagues.aggregate(m=Max("order"))["m"] or 0
                form.instance.order = current_max + 1
                self.object = form.save()
                if self.object.league_type == League.Type.RESCUE:
                    # A Rescue league is deterministic: it competes in
                    # exactly one source-CMS league (rescue_subleague),
                    # so the two stages it always needs are provisioned
                    # right here instead of left for the host to figure
                    # out by hand. See rescue.league_provisioning.
                    provision_default_stages(self.object)
        except IntegrityError:
            # With the tournament row locked, order-unique collisions
            # are no longer possible. This remains the catch-all for
            # the abbrev/name UNIQUE constraint races between two
            # concurrent creates (both passing validate_unique).
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. Try a different value.",
            )
            return self.form_invalid(form)
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=self.object.abbrev,
        )


class LeagueDetailView(PublicOrMemberMixin, _LeagueScopedMixin, TemplateView):
    """League detail = metadata + reorderable stages list.

    Read-gated like LeagueListView. Host-only chrome (edit/delete
    buttons, drag handles, new-stage button) is template-gated on
    ``can_edit``.
    """

    template_name = "league/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        # ``has_frozen_entries`` is an EXISTS subquery, evaluated once
        # per stage row — cheaper than N+1 ``entries.filter(...).exists()``
        # calls the template would otherwise trigger to gate the
        # per-stage "Unfreeze" button.
        # ``select_related("soccer_config")`` is kept for forward
        # compatibility; the RR branch no longer reads rr_legs from
        # config, but other callers may still access soccer_config
        # attributes without an extra query.
        stages = list(
            self.get_league()
            .stages.select_related("soccer_config")
            .annotate(
                has_frozen_entries=Exists(
                    StageEntry.objects.filter(stage=OuterRef("pk"), frozen_at__isnull=False)
                )
            )
            .order_by("order")
        )
        # ``_fixture_summaries_for_league`` fetches all Match and
        # StageRound rows for the league in exactly two queries,
        # regardless of how many stages exist.  The old
        # ``_fixture_summary(stage)`` was called per-stage and issued
        # 1-3 queries each, causing an O(stages) spike on a PUBLIC page.
        summaries = _fixture_summaries_for_league(self.get_league(), stages)
        # The Advance CTA is host-only (template also gates on
        # can_edit). Skip the expensive _advance_state computation for
        # non-host viewers so public/viewer requests don't pay the
        # standings+cut compute cost.
        can_edit = can_edit_tournament(self.request.user, self.tournament)
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
        if can_edit:
            for idx, stage in enumerate(stages[:-1]):
                nxt = stages[idx + 1]
                if stage.league_app != "soccer" or nxt.league_app != "soccer":
                    continue
                stage.advance_state = _advance_state(nxt)
                stage.advance_target_pk = nxt.pk
                stage.advance_target_name = nxt.name
        ctx["stages"] = stages
        ctx["can_edit"] = can_edit
        # Inline standings panel: the league detail page is the natural
        # "what's happening in this league" hub, so the standings of
        # the most recently active stage belong on it. Pick the
        # highest-order stage that has matches (the "current" stage in
        # a Group → Knockout flow); skip the panel if no stage has
        # matches yet (pre-fixtures-generated state). One extra
        # standings.compute() call per page render -- 2 queries plus
        # an O(n log n) Python sort. Acceptable at the per-league
        # scale; the public-page query budget regression test pins
        # this against future N+1 regressions.
        from soccer import standings as _standings_mod

        featured = next((s for s in reversed(stages) if s.fixture_summary), None)
        if featured is not None:
            ctx["featured_stage"] = featured
            ctx["featured_standings_rows"] = _standings_mod.compute(featured)

        # "Up next" panel: the league-wide list of matches still to be
        # played, soonest first. The standings panel answers "where do
        # things stand"; this answers "what plays next". League-wide
        # (not featured-stage-only) so a Group→Knockout league still
        # shows whatever has the nearest kickoff. One query, bounded by
        # the LIMIT slice and select_related to keep the public page's
        # query budget flat. Matches without a scheduled_start sort last
        # (nulls_last) and render a "TBD" time.
        from soccer.models import Match

        upcoming = list(
            Match.objects.filter(
                stage__league=self.get_league(),
                status=Match.Status.SCHEDULED,
                is_bye=False,
            )
            .select_related("home_team", "away_team", "venue", "stage")
            .order_by(F("scheduled_start").asc(nulls_last=True), "stage__order", "sequence")[
                :UPCOMING_MATCHES_LIMIT
            ]
        )
        ctx["upcoming_matches"] = upcoming
        # Only label each row with its stage when the queue actually
        # spans more than one stage — otherwise the tag is noise that
        # repeats the (single) stage name on every row.
        ctx["upcoming_multistage"] = len({m.stage_id for m in upcoming}) > 1
        # True league-wide count of still-to-play matches, so the header
        # can say "next 6 of 23" rather than implying only 6 remain.
        # Reuses the already-computed fixture summaries (outstanding_count
        # is SCHEDULED non-bye matches per stage) — no extra query.
        ctx["upcoming_total"] = sum(
            s.fixture_summary.outstanding_count for s in stages if s.fixture_summary
        )
        return ctx


class LeagueUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a league. Host-only. Uses _LeagueScopedMixin to resolve the
    target row; UpdateView's get_object is overridden to defer to
    self.get_league() so a single code path resolves the league.
    """

    form_class = LeagueForm
    template_name = "league/form.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["form_title"] = f"Edit {self.object.abbrev}"
        ctx["submit_label"] = "Save"
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={"slug": self.tournament.slug, "abbrev": self.object.abbrev},
        )

    def form_valid(self, form):
        # Mirror of LeagueCreateView race handling: validate_unique catches
        # the common case, but concurrent renames can race at the DB layer.
        try:
            with transaction.atomic():
                return super().form_valid(form)
        except IntegrityError:
            form.add_error(
                "abbrev",
                "A league with this name or abbrev already exists. Try a different value.",
            )
            return self.form_invalid(form)


class LeagueDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a league. Host-only. Typed-abbrev confirmation.

    Four safeguards on top of the baseline DeleteView:

    1. HTTP DELETE is stripped from http_method_names for the same
       reason TournamentDeleteView does so: Django's DeletionMixin
       wires .delete() to dispatch independently of .post(), so an
       authenticated host with a CSRF token could bypass the typed
       confirmation. We only want browser GET+POST.

    2. Typed-abbrev re-entry gate (mismatch -> re-render).

    3. AC #5 pre-check: refuse if ``teams.exists()``. To close the
       TOCTOU window between the pre-check and the actual delete,
       the whole post path runs inside ``transaction.atomic()`` with
       the league row locked via ``select_for_update``. On
       PostgreSQL this also blocks concurrent INSERTs on
       ``Team.league`` that reference the locked row, so a team
       cannot sneak in after the pre-check and be cascade-deleted
       silently. SQLite's row-level lock semantics are weaker but
       the serialisation still matches at the wall-clock boundary.

    4. ProtectedError catch: a last-resort fallback in case the
       locked pre-check in (3) was somehow bypassed (broken lock
       semantics, future cascade path) and a PROTECTed relation
       blocks the cascade. The error message stays generic because
       the caught exception doesn't carry enough detail to name the
       specific blocker.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "league/delete.html"

    def get_object(self, queryset=None):
        return self.get_league()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.object
        ctx.setdefault("confirm_error", None)
        return ctx

    def post(self, request, *args, **kwargs):
        # The confirm-abbrev check lives outside the transaction: a
        # mismatch should re-render without opening a write connection.
        self.object = self.get_object()
        confirm = request.POST.get("confirm_abbrev", "").strip().upper()
        if confirm != self.object.abbrev:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                f"Type the league abbrev '{self.object.abbrev}' exactly to confirm."
            )
            return self.render_to_response(ctx)

        blocked_team_count = 0
        try:
            with transaction.atomic():
                # Lock the target row so a concurrent team insert
                # referencing this league serialises against us. The
                # re-fetch is required because select_for_update cannot
                # run on an already-loaded instance.
                locked = League.objects.select_for_update().filter(pk=self.object.pk).get()
                self.object = locked
                blocked_team_count = locked.teams.count()
                if blocked_team_count == 0:
                    # Proceed with the real delete inside the locked
                    # transaction; super().post() calls self.object.delete()
                    # and redirects to get_success_url on success.
                    return super().post(request, *args, **kwargs)
                # Fall through to the post-atomic render below; the
                # empty transaction commits and releases the row lock.
        except ProtectedError:
            ctx = self.get_context_data(object=self.object)
            ctx["confirm_error"] = (
                "This league cannot be deleted because one of its "
                "rows is referenced by a protected relationship. "
                "Resolve the blocker and try again."
            )
            return self.render_to_response(ctx)

        ctx = self.get_context_data(object=self.object)
        ctx["confirm_error"] = (
            f"This league has {blocked_team_count} team(s). Remove "
            "teams first, or withdraw them, before deleting the "
            "league."
        )
        return self.render_to_response(ctx)

    def get_success_url(self):
        return reverse(
            "tournament:league_list",
            kwargs={"slug": self.tournament.slug},
        )


def _reindex_order_inner(queryset, ordered_ids):
    """Two-pass reindex assuming ordered_ids is validated to match the
    queryset's pk set exactly.

    Pass 1 assigns each row a temporary ``order`` value that is
    guaranteed to be:

    * unique across the set (bijective with rank), and
    * strictly greater than every ``order`` currently persisted for the
      queryset,

    so the per-parent ``UniqueConstraint(order)`` can never fire
    mid-update. The temporary base is computed inside this helper from
    the queryset's current Max("order") plus the number of rows being
    reindexed, then each pk gets ``base + rank``. This is safe against
    legacy data with arbitrarily large ``order`` values (no hard-coded
    million-offset assumption) and against pk ranges that exceed 1e6.

    Pass 2 assigns the final 1..N ranks in submitted sequence.

    The caller MUST wrap in ``transaction.atomic()`` and hold a
    ``select_for_update()`` on the parent row; this helper does not
    take the lock itself, because it runs inside endpoints that have
    already validated the ordered_ids against the locked queryset.
    """
    current_max = queryset.aggregate(m=Max("order"))["m"] or 0
    temp_base = current_max + len(ordered_ids) + 1
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=temp_base + rank)
    for rank, pk in enumerate(ordered_ids, start=1):
        queryset.filter(pk=pk).update(order=rank)


class _ReorderPostMixin:
    """Shared POST flow for League and Stage reorder endpoints.

    Subclasses implement two tiny hooks:

    * ``acquire_reorder_lock()`` — take a ``select_for_update()``
      on the parent row (Tournament for leagues, League for stages)
      so that concurrent reorders and concurrent create/delete of
      child rows serialise against each other.
    * ``get_reorder_queryset()`` — return the scoped queryset of
      reorderable rows (e.g. ``self.tournament.leagues.all()``).

    The mixin then parses the JSON body, validates the id-set
    against the locked queryset, and runs ``_reindex_order_inner``
    all inside a single ``transaction.atomic()``. Returning a 400
    from inside the atomic block rolls the empty transaction back
    cleanly; no writes have happened before that branch.
    """

    http_method_names = ["post", "options"]

    def acquire_reorder_lock(self):  # pragma: no cover - abstract
        raise NotImplementedError

    def get_reorder_queryset(self):  # pragma: no cover - abstract
        raise NotImplementedError

    def post(self, request, *args, **kwargs):
        try:
            body = json.loads(request.body.decode("utf-8"))
        except json.JSONDecodeError, UnicodeDecodeError:
            return JsonResponse({"error": "invalid_json"}, status=400)

        ordered_ids = body.get("ordered_ids")
        if not isinstance(ordered_ids, list) or not all(isinstance(x, int) for x in ordered_ids):
            return JsonResponse({"error": "malformed_body"}, status=400)

        # Reject duplicates BEFORE the set-equality check. Without this,
        # ordered_ids=[1, 1, 2] against current_ids={1, 2} would pass the
        # missing/extra diff (both sets equal) but then reindex would
        # update pk 1 twice and leave pk 2 at a stale order.
        if len(ordered_ids) != len(set(ordered_ids)):
            return JsonResponse({"error": "duplicate_ids"}, status=400)

        with transaction.atomic():
            self.acquire_reorder_lock()
            queryset = self.get_reorder_queryset()
            current_ids = set(queryset.values_list("pk", flat=True))
            submitted_ids = set(ordered_ids)
            missing = sorted(current_ids - submitted_ids)
            extra = sorted(submitted_ids - current_ids)
            if missing or extra:
                return JsonResponse(
                    {
                        "error": "id_set_mismatch",
                        "detail": {"missing": missing, "extra": extra},
                    },
                    status=400,
                )
            _reindex_order_inner(queryset, ordered_ids)

        return HttpResponse(status=204)


class LeagueReorderView(HostRequiredMixin, _ReorderPostMixin, View):
    """POST JSON {"ordered_ids": [pk, ...]} to reorder leagues."""

    def acquire_reorder_lock(self):
        Tournament.objects.select_for_update().filter(pk=self.tournament.pk).get()

    def get_reorder_queryset(self):
        return self.tournament.leagues.all()


class StageCreateView(HostRequiredMixin, _LeagueScopedMixin, CreateView):
    """Create a new stage within a league. Host-only.

    ``league_app`` is hardcoded to ``"soccer"`` (the only supported
    league app). ``order`` is set to max(existing)+1. ``status`` stays
    at the model default.
    """

    form_class = StageForm
    template_name = "stage/form.html"

    def get_league(self):
        league = super().get_league()
        if league.league_type != League.Type.SOCCER:
            raise Http404
        return league

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["form_title"] = f"New stage in {self.get_league().abbrev}"
        ctx["submit_label"] = "Create"
        return ctx

    def form_valid(self, form):
        league = self.get_league()
        form.instance.league = league
        form.instance.league_app = "soccer"
        with transaction.atomic():
            # Lock the league row to serialise concurrent stage
            # creates. Without this lock, two POSTs can compute the
            # same Max("order") and the second collides on
            # core_stage_league_order_uniq. Mirrors LeagueCreateView's
            # tournament-row lock pattern.
            League.objects.select_for_update().filter(pk=league.pk).get()
            current_max = league.stages.aggregate(m=Max("order"))["m"] or 0
            form.instance.order = current_max + 1
            self.object = form.save()
            # Write the one-to-one SoccerStageConfig in the same
            # transaction so a stage never exists without the config
            # value fixture generation requires.
            form.apply_config(self.object)
        return redirect(
            "tournament:league_detail",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
        )


class StageUpdateView(HostRequiredMixin, _LeagueScopedMixin, UpdateView):
    """Edit a stage. Host-only. URL carries both <abbrev> and <pk>;
    the view enforces that the stage belongs to the league so URL
    tampering ("edit pk=42 under league=IR even though pk=42 is in
    league=VIS") 404s instead of quietly editing the wrong row.
    """

    form_class = StageForm
    template_name = "stage/form.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().stages.filter(league_app="soccer")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["form_title"] = f"Edit stage: {self.object.name}"
        ctx["submit_label"] = "Save"
        return ctx

    def form_valid(self, form):
        with transaction.atomic():
            self.object = form.save()
            # Upsert the SoccerStageConfig alongside the stage edit so a
            # stage-type change and its matching config value commit
            # together (apply_config nulls the other type fields).
            form.apply_config(self.object)
        return redirect(self.get_success_url())

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )


class StageDeleteView(HostRequiredMixin, _LeagueScopedMixin, DeleteView):
    """Delete a stage. Host-only. Single-button confirmation.

    Four safeguards on top of the baseline DeleteView:

    1. HTTP DELETE is stripped from ``http_method_names`` for the same
       reason it is stripped from tournament and league delete:
       Django's ``DeletionMixin.delete()`` is wired to ``View.dispatch``
       independently of ``post()``, so an authenticated host with a
       CSRF token could bypass the status/entries pre-checks by
       sending a raw ``DELETE /t/.../stages/<pk>/delete/`` request.

    2. ``stage.status != DRAFT`` refuses deletion once fixture
       generation or match results have advanced the stage; removing
       it would erase fixtures and results along with it.

    3. ``stage.entries.exists()`` refuses deletion while frozen
       participation records exist (StageEntry is the SSOT for
       standings and fixtures). A draft stage without entries is the
       only deletable shape.

    4. Both pre-checks + the delete itself run inside
       ``transaction.atomic()`` with a ``select_for_update`` on the
       stage row, so a concurrent INSERT on ``StageEntry.stage``
       cannot land between the pre-check and the cascade and be
       silently cascade-deleted.

    ``RestrictedError`` covers the ``SoccerStageConfig.seed_source_stage``
    RESTRICT path today; the error message stays generic because the
    exception does not carry enough detail to name the blocker.
    """

    http_method_names = ["get", "post", "head", "options"]
    template_name = "stage/delete.html"
    pk_url_kwarg = "pk"

    def get_queryset(self):
        return self.get_league().stages.filter(league_app="soccer")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tournament"] = self.tournament
        ctx["league"] = self.get_league()
        ctx["stage"] = self.object
        ctx.setdefault("delete_error", None)
        return ctx

    def get_success_url(self):
        return reverse(
            "tournament:league_detail",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.get_league().abbrev,
            },
        )

    def post(self, request, *args, **kwargs):
        self.object = self.get_object()
        # All state checks and the delete itself must share one atomic
        # block, with the stage row locked, so that a concurrent
        # INSERT on StageEntry.stage cannot slip past the entry check
        # and be cascade-deleted. Render the refusal templates AFTER
        # the atomic block so the response is built outside the
        # transaction; we carry the reason out via a local.
        refusal = None
        try:
            with transaction.atomic():
                locked = Stage.objects.select_for_update().filter(pk=self.object.pk).get()
                self.object = locked
                if locked.status != Stage.Status.DRAFT:
                    refusal = (
                        f"This stage is {locked.get_status_display().lower()}, "
                        "not draft. Stages that have been opened or "
                        "completed cannot be deleted; archive the "
                        "tournament instead."
                    )
                elif locked.entries.exists():
                    entry_count = locked.entries.count()
                    refusal = (
                        f"This stage has {entry_count} entered team(s). "
                        "Remove entries first before deleting the stage."
                    )
                else:
                    return super().post(request, *args, **kwargs)
        except RestrictedError:
            ctx = self.get_context_data(object=self.object)
            ctx["delete_error"] = (
                "This stage cannot be deleted because another stage's "
                "seed source points at it. Reassign or delete the "
                "dependent stage first."
            )
            return self.render_to_response(ctx)

        # Atomic exited cleanly without deleting: render the refusal.
        ctx = self.get_context_data(object=self.object)
        ctx["delete_error"] = refusal
        return self.render_to_response(ctx)


class StageReorderView(HostRequiredMixin, _LeagueScopedMixin, _ReorderPostMixin, View):
    """POST JSON {"ordered_ids": [pk, ...]} to reorder stages within
    a league. Same shape and race-safety contract as LeagueReorderView;
    scope differs (locks ``League`` row, operates on ``league.stages``).
    """

    def acquire_reorder_lock(self):
        League.objects.select_for_update().filter(pk=self.get_league().pk).get()

    def get_reorder_queryset(self):
        return self.get_league().stages.all()

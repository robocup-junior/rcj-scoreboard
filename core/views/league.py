"""League list / detail / CRUD / reorder views."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from itertools import pairwise

from django.db import transaction
from django.db.models import Exists, F, OuterRef
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.tournament import LeagueForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
)
from core.models import League, StageEntry, StageRound
from core.roles import Cap
from core.views.ordering import AppendOrderMixin, ReorderMixin
from rescue.league_provisioning import provision_rescue_league
from soccer import standings
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    Match,
)
from soccer.views.advance import _advance_state

#: How many upcoming matches the league-detail "Up next" panel shows.
UPCOMING_MATCHES_LIMIT = 6


@dataclass
class _FixtureSummary:
    match_count: int
    round_count: int | None
    # Counted like soccer.run_state's Progress header: byes excluded,
    # cancelled matches in neither bucket.
    reported_count: int = 0
    outstanding_count: int = 0


def _se_round_count(rows) -> int | None:
    buckets = set()
    for row in rows:
        code = row["code"]
        if not code or ":" not in code:
            continue
        # Split on the first colon only: labels such as "R16:3" contain another.
        label = code.partition(":")[2]
        if label.startswith(("QF", "SF")):
            buckets.add(label[:2])
        elif label.startswith("R") and ":" in label:
            buckets.add(label.split(":", 1)[0])
        else:
            buckets.add(label)
    return len(buckets) or None


def _rr_round_count(rows) -> int | None:
    # Derived from the generated matches rather than the mutable rr_legs
    # config, so a post-freeze config edit cannot shift the displayed count.
    group_teams = defaultdict(set)
    for row in rows:
        if row["home_team_id"] is not None and row["away_team_id"] is not None:
            group_teams[row["group"]].update((row["home_team_id"], row["away_team_id"]))
    sizes = {len(teams) for teams in group_teams.values()}
    if len(sizes) != 1:
        return None
    n = sizes.pop()
    if n < 2:
        return None
    legs, remainder = divmod(len(rows), len(group_teams) * n * (n - 1) // 2)
    if remainder or legs not in (1, 2):
        return None
    return legs * (n if n % 2 else n - 1)


def _summarise(stage, rows, stage_round_count) -> _FixtureSummary:
    played = [row for row in rows if not row["is_bye"]]
    if stage.stage_type == STAGE_TYPE_SWISS:
        round_count = stage_round_count
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        round_count = _se_round_count(rows)
    elif stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        round_count = _rr_round_count(rows)
    else:
        round_count = None
    return _FixtureSummary(
        match_count=len(rows),
        round_count=round_count,
        reported_count=sum(row["status"] in Match.REPORTED_STATUSES for row in played),
        outstanding_count=sum(row["status"] == Match.Status.SCHEDULED for row in played),
    )


def _fixture_summaries(league, stages) -> dict[int, _FixtureSummary]:
    """``{stage_id: summary}`` for stages with matches, in two queries for the whole league."""
    rows_by_stage = defaultdict(list)
    for row in Match.objects.filter(stage__league=league).values(
        "stage_id", "code", "group", "home_team_id", "away_team_id", "status", "is_bye"
    ):
        rows_by_stage[row["stage_id"]].append(row)
    rounds_by_stage = Counter(
        StageRound.objects.filter(stage__league=league).values_list("stage_id", flat=True)
    )
    return {
        stage.id: _summarise(stage, rows_by_stage[stage.id], rounds_by_stage[stage.id])
        for stage in stages
        if rows_by_stage.get(stage.id)
    }


def next_stage_ready(summary) -> bool:
    """A source stage can seed a next stage once it has results and nothing left to play."""
    return summary is not None and summary.reported_count > 0 and summary.outstanding_count == 0


class _LeagueOrderMixin:
    def order_parent(self):
        return self.tournament

    def order_siblings(self):
        return self.tournament.leagues.all()


class LeagueListView(PublicOrMemberMixin, ListView):
    template_name = "league/list.html"
    context_object_name = "leagues"

    def get_queryset(self):
        return self.tournament.leagues.order_by("order", "name")


class _LeagueFormMixin(FormPageMixin, UniqueRaceMixin):
    form_class = LeagueForm
    template_name = "league/form.html"
    integrity_error_field = "abbrev"
    integrity_error_message = (
        "A league with this name or abbrev already exists. Try a different value."
    )

    def get_success_url(self):
        return self.url("tournament:league_detail", abbrev=self.object.abbrev)

    def get_cancel_url(self):
        return reverse("tournament:league_list", kwargs={"slug": self.tournament.slug})


# Create and reorder lock the tournament (the order parent): they re-check the archive
# on the locked row (#213).
class LeagueCreateView(
    TournamentLockedPostMixin,
    CapabilityRequiredMixin,
    _LeagueOrderMixin,
    AppendOrderMixin,
    _LeagueFormMixin,
    CreateView,
):
    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    submit_label = "Create"

    def get_form_title(self):
        return "New league"

    def form_valid(self, form):
        form.instance.tournament = self.tournament
        with transaction.atomic():
            response = super().form_valid(form)
            if self.object is not None and self.object.league_type == League.Type.RESCUE:
                # A Rescue league's subleague fully determines the stages it needs.
                provision_rescue_league(self.object, form.cleaned_data["rescue_subleague"])
        return response


class LeagueDetailView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    template_name = "league/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        # EXISTS annotation gates the per-stage Unfreeze button without N+1 queries.
        stages = list(
            self.league.stages.select_related("soccer_config")
            .annotate(
                has_frozen_entries=Exists(
                    StageEntry.objects.filter(stage=OuterRef("pk"), frozen_at__isnull=False)
                )
            )
            .order_by("order")
        )
        summaries = _fixture_summaries(self.league, stages)
        can_schedule_edit = Cap.SCHEDULE_EDIT in self.staff.caps(self.league)
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
            stage.can_generate_next = False
        # The Advance CTA needs schedule rights; skip its standings compute for everyone else.
        if can_schedule_edit:
            for stage, nxt in pairwise(stages):
                if stage.league_app != "soccer" or nxt.league_app != "soccer":
                    continue
                stage.advance_state = _advance_state(nxt)
                stage.advance_target_pk = nxt.pk
                stage.advance_target_name = nxt.name
            # Only the last stage can spawn a next one; earlier ones have the Advance CTA.
            if stages and stages[-1].league_app == "soccer":
                stages[-1].can_generate_next = next_stage_ready(stages[-1].fixture_summary)
        ctx["stages"] = stages

        # Standings panel for the latest stage that has matches.
        featured = next((s for s in reversed(stages) if s.fixture_summary), None)
        if featured is not None:
            ctx["featured_stage"] = featured
            ctx["featured_standings_rows"] = standings.compute(featured)

        upcoming = list(
            Match.objects.filter(
                stage__league=self.league, status=Match.Status.SCHEDULED, is_bye=False
            )
            .select_related("home_team", "away_team", "field", "stage")
            .order_by(F("scheduled_start").asc(nulls_last=True), "stage__order", "sequence")[
                :UPCOMING_MATCHES_LIMIT
            ]
        )
        ctx["upcoming_matches"] = upcoming
        # Stage tags on each row are noise unless the queue spans several stages.
        ctx["upcoming_multistage"] = len({m.stage_id for m in upcoming}) > 1
        ctx["upcoming_total"] = sum(s.outstanding_count for s in summaries.values())
        return ctx


class LeagueUpdateView(CapabilityRequiredMixin, LeagueScopedMixin, _LeagueFormMixin, UpdateView):
    required_caps = Cap.LEAGUE_CONFIGURE

    def get_object(self, queryset=None):
        return self.league

    def get_form_title(self):
        return f"Edit {self.object.abbrev}"


class LeagueDeleteView(CapabilityRequiredMixin, LeagueScopedMixin, ConfirmDeleteView):
    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    confirm_field = "confirm_abbrev"
    submit_label = "Delete league"

    def get_object(self, queryset=None):
        return self.league

    def get_confirm_value(self):
        return self.object.abbrev

    def normalize_confirm(self, typed):
        return typed.strip().upper()

    def get_confirm_heading(self):
        return f"Delete league: {self.object.abbrev} — {self.object.name}"

    def get_confirm_warning(self):
        return (
            f"Deleting this league also removes its {self.object.stages.count()} stage(s) "
            f"and any teams registered to it (currently: {self.object.teams.count()})."
        )

    def check_deletable(self):
        # Runs under the league row lock, so a team cannot be added between
        # this check and the cascade.
        team_count = self.object.teams.count()
        if team_count:
            return (
                f"This league has {team_count} team(s). Remove teams first, "
                "or withdraw them, before deleting the league."
            )
        return None

    def get_success_url(self):
        return reverse("tournament:league_list", kwargs={"slug": self.tournament.slug})

    def get_cancel_url(self):
        return self.url("tournament:league_detail")


class LeagueReorderView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, _LeagueOrderMixin, ReorderMixin, View
):
    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE

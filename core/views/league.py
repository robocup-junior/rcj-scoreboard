"""League list / detail / CRUD / reorder views."""

from itertools import pairwise

from django.contrib import messages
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
from core.models import League, StageEntry
from core.roles import Cap
from core.stage_summary import fixture_summaries
from core.todo import TodoContext, build_panel, league_todo, next_step, stage_step
from core.views.ordering import AppendOrderMixin, ReorderMixin
from rescue.league_provisioning import provision_rescue_league
from soccer import ranking, standings
from soccer.models import STAGE_TYPE_SINGLE_ELIM, Match
from soccer.views.advance import _advance_state

#: How many upcoming matches the league-detail "Up next" panel shows.
UPCOMING_MATCHES_LIMIT = 6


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
            elif self.object is not None:
                # Reviewer grants cover the sport's leagues created later.
                from rescue.documents import sync_reviewer_rows

                sync_reviewer_rows(self.tournament)
                if self.object.league_type == League.Type.SOCCER:
                    messages.info(
                        self.request,
                        "League created. Its team materials (team description paper, poster, video "
                        "and engineering journal) are not set up yet: this page offers to do that.",
                    )
        return response


class LeagueDetailView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    template_name = "league/detail.html"

    def _materials_offer(self):
        """The standard soccer materials this league could be set up with, offered (never
        created) to those who configure materials. Empty when there is nothing to offer."""
        if (
            self.league.league_type != League.Type.SOCCER
            or self.tournament.is_archived
            or Cap.DOCS_CONFIGURE not in self.staff.caps(self.league)
        ):
            return []
        from rescue.materials import materials_offer

        return materials_offer(self.league)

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
        todo_ctx = TodoContext.load(self.tournament, staff=self.staff, leagues=[self.league])
        todo_items = league_todo(self.league, ctx=todo_ctx)
        summaries = (
            todo_ctx.data["soccer"].summaries
            if "soccer" in todo_ctx.data
            else fixture_summaries(stages)
        )
        can_schedule_edit = Cap.SCHEDULE_EDIT in self.staff.caps(self.league)
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
            # The row's one plain link: next round, Advance or Final ranking (the engine).
            stage.next_step = stage_step(todo_items, stage, self.staff)
            stage.can_end_early = False
            stage.can_add_after = False
        # The Advance CTA needs schedule rights; skip its standings compute for everyone else.
        if can_schedule_edit:
            for stage, nxt in pairwise(stages):
                if stage.league_app != "soccer" or nxt.league_app != "soccer":
                    continue
                stage.advance_state = _advance_state(nxt)
                stage.advance_target_pk = nxt.pk
                stage.advance_target_name = nxt.name
        # Only the last stage can end early into a new stage; earlier ones use Advance.
        if stages and stages[-1].fixture_summary is not None:
            stages[-1].can_end_early = stages[-1].fixture_summary.can_end_early
        # Only a finished last stage can take a new one after it, through "More".
        last = stages[-1] if stages else None
        if last is not None and last.league_app == "soccer" and last.fixture_summary is not None:
            last.can_add_after = last.fixture_summary.is_complete
        ctx["stages"] = stages
        self._add_todo(ctx, todo_ctx, todo_items)
        ctx["materials_offer"] = self._materials_offer()

        # Standings panel for the latest stage that has matches.
        featured = next((s for s in reversed(stages) if s.fixture_summary), None)
        if featured is not None:
            ctx["featured_stage"] = featured
            if featured.stage_type == STAGE_TYPE_SINGLE_ELIM:
                featured_ranking = ranking.final_ranking(featured)
                ctx["featured_ranking"] = featured_ranking if featured_ranking.has_results else None
            else:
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

    def _add_todo(self, ctx, todo_ctx, todo_items):
        """The "To do" panel (staff only) and the one Next step for the bottom bar."""
        ctx["todo_panel"] = None
        ctx["todo_next"] = None
        if not self.staff.has_role:
            return
        archived = self.tournament.is_archived
        ctx["todo_panel"] = build_panel(
            todo_items,
            staff=self.staff,
            now=todo_ctx.now,
            started=todo_ctx.now >= todo_ctx.event_start,
            read_only=archived,
        )
        ctx["todo_archived"] = archived
        if not archived:
            ctx["todo_next"] = next_step(todo_items, self.staff)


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

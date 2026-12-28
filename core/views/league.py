"""League detail / CRUD / reorder views, plus the catalog league picker."""

import datetime
import math
from collections import Counter
from dataclasses import dataclass
from fractions import Fraction
from itertools import groupby, pairwise
from urllib.parse import urlencode

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.http import QueryDict
from django.shortcuts import redirect
from django.template.loader import render_to_string
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.utils.safestring import mark_safe
from django.views import View
from django.views.generic import TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.calendar.component import app_page_context
from core.calendar.hours import TournamentHours, tournament_days
from core.calendar.page import build_calendar_data, league_only
from core.calendar.public import page_context
from core.forms.league import CatalogLeaguePicker, LeagueForm
from core.i18n import choice
from core.league_catalog import BY_KEY, CATALOG, CatalogLeague, catalog_entry_by_name
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    archived_response,
)
from core.models import Field, League, StageEntry
from core.roles import Cap
from core.setup import setup_templates, wizard
from core.setup.leagues import create_catalog_leagues
from core.setup.todo import TodoContext, build_panel, league_todo, next_step, stage_step
from core.sports import SPORTS_BY_KEY, league_tool_links
from core.stage_summary import fixture_summaries
from core.views.ordering import AppendOrderMixin, ReorderMixin
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.web.nav import NextUrlMixin
from rescue.league_provisioning import ADDABLE_STAGES, free_stage_name, provision_rescue_league
from rescue.publishing import overall_published, published_stages
from soccer.league_provisioning import provision_catalog_league
from soccer.match_codes import MatchCodeTaken
from soccer.models import (
    STAGE_TYPE_SINGLE_ELIM,
    Match,
    ScheduleTemplate,
)
from soccer.publish.snapshot import published_view
from soccer.results import place_overrides, standings
from soccer.results import stage_ranking as ranking
from soccer.results.overall import final_ranking_context, final_ranking_published
from soccer.results.scoring import counted_note_context
from soccer.services.advance import advance_state
from soccer.stages import run_state
from soccer.stages.format_suggestions import format_minutes, suggest_formats

#: How many upcoming matches the league-detail "Up next" panel shows.
UPCOMING_MATCHES_LIMIT = 6
_EPOCH = datetime.datetime.min.replace(tzinfo=datetime.UTC)


def _window_minutes(starts_at, ends_at) -> int:
    day = datetime.date.min
    span = datetime.datetime.combine(day, ends_at) - datetime.datetime.combine(day, starts_at)
    return int(span.total_seconds() // 60)


def format_suggestion_inputs(league) -> dict:
    """``suggest_formats`` kwargs for ``league``, sized by the fields that may host it.

    Field time is summed from every availability window, as auto-placement reads them;
    other leagues sharing a field are not subtracted. The slot (``ScheduleTemplate`` or the
    league's own override, buffer included) is rounded up to whole
    minutes because auto-placement starts matches on the minute.
    """
    tournament = league.tournament
    fields = list(Field.usable_by(league).filter(is_test=False))
    hours = TournamentHours(tournament, fields)
    minutes_by_field = Counter()
    for field in fields:
        for day in tournament_days(tournament):
            for starts_at, ends_at in hours.placement(field, league, day):
                minutes_by_field[field.pk] += _window_minutes(starts_at, ends_at)
    total = sum(minutes_by_field.values())
    n_fields = len(minutes_by_field)
    template = ScheduleTemplate.objects.filter(tournament=tournament).first() or ScheduleTemplate()
    # The slot already includes the buffer; a league may override it.
    override = getattr(getattr(league, "schedule_overrides", None), "match_duration", None)
    slot = override or template.default_match_duration
    return {
        "n_teams": league.teams.count(),
        "n_fields": n_fields,
        # Exact, so available_minutes * n_fields gives back the summed total.
        "available_minutes": Fraction(total, n_fields) if total else None,
        "slot_minutes": math.ceil(slot.total_seconds() / 60),
    }


class _LeagueOrderMixin:
    def order_parent(self):
        return self.tournament

    def order_siblings(self):
        return self.tournament.leagues.all()


class LeagueListRedirect(PublicOrMemberMixin, View):
    def get(self, request, **kwargs):
        manages = (
            not self.tournament.is_archived and Cap.TOURNAMENT_LEAGUES_MANAGE in self.staff.caps()
        )
        page = "tournament:league_select" if manages else "tournament:dashboard"
        return redirect(page, slug=self.tournament.slug)


def managed_leagues(tournament):
    """The rows of the Choose leagues page's list, with why Delete is off for a league in use."""
    leagues = _with_usage(tournament.leagues.order_by("order", "name"))
    rows = list(leagues.annotate(stage_count=Count("stages", distinct=True)))
    for league in rows:
        league.sport = SPORTS_BY_KEY.get(league.league_type)
        league.in_use = _in_use(league)
    return rows


class _LeagueFormMixin(FormPageMixin, UniqueRaceMixin):
    form_class = LeagueForm
    template_name = "league/form.html"
    integrity_error_field = "abbrev"
    integrity_error_message = (
        "A league with this name or abbrev already exists. Try a different value."
    )

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "may_set_tournament_grid": Cap.TOURNAMENT_SETTINGS in self.staff.caps(),
        }

    def get_success_url(self):
        return self.url("tournament:league_detail", abbrev=self.object.abbrev)

    def get_cancel_url(self):
        return reverse("tournament:league_select", kwargs={"slug": self.tournament.slug})


# Create and reorder lock the tournament (the order parent): they re-check the archive
# on the locked row (#213).
class LeagueCreateView(
    NextUrlMixin,
    TournamentLockedPostMixin,
    CapabilityRequiredMixin,
    _LeagueOrderMixin,
    AppendOrderMixin,
    _LeagueFormMixin,
    CreateView,
):
    """Add league: an own league, or one pre-filled from a catalog league (``?template=``).

    The form's POST carries the template it was filled from in a hidden field, only when that
    league could be added; a page opened for a league already there saves an own league.
    """

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    submit_label = "Add league"

    def get_form_title(self):
        return "Add league"

    def _sport(self):
        # ``?sport=``: opened from that sport's overview, the new league plays it.
        sport = self.request.GET.get("sport")
        return sport if sport in League.Type.values else None

    @cached_property
    def template_rows(self) -> list[_PickerRow]:
        """The catalog leagues the template drop-down offers (on POST, read under the lock)."""
        sport = self._sport()
        rows = _picker_rows(self.tournament)[0]
        return [row for row in rows if sport is None or row.entry.league_type == sport]

    def template_entry(self) -> CatalogLeague | None:
        data = self.request.POST if self.request.method == "POST" else self.request.GET
        key = data.get("template")
        return next((r.entry for r in self.template_rows if r.entry.key == key and r.addable), None)

    def get_initial(self):
        entry = self.template_entry()
        if entry is None:
            # "Own league (empty)" reloads the form; it keeps the answer to what the league plays.
            plays = self.request.GET.get("league_type")
            if plays in League.Type.values:
                return {**super().get_initial(), "league_type": plays}
            return super().get_initial()
        return {
            **super().get_initial(),
            "name": entry.name,
            "abbrev": entry.abbrev,
            "league_type": entry.league_type,
            # shortcut: a standard field type the organizers deleted shows as None here (ticking
            # restores it, TP-10); restore it on save if hosts ask for that.
            "table_type": entry.table_type,
            "bye_home_goals": entry.bye_home_goals,
            "rescue_subleague": entry.subleague,
        }

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "sport": self._sport()}

    def get_context_data(self, **kwargs):
        # Only the leagues Add league may create are offered; the help text says why others are not.
        # Each answer to "What does this league play?" offers its own standard leagues.
        rows = [row for row in self.template_rows if row.addable]
        groups = groupby(rows, key=lambda row: row.entry.league_type)
        template_panels = [
            (
                key,
                [
                    ("", "Own league (empty)"),
                    *((r.entry.key, f"{r.entry.abbrev} — {r.entry.name}") for r in rs),
                ],
            )
            for key, rs in groups
        ]
        entry = self.template_entry()
        return super().get_context_data(
            template_panels=template_panels,
            # The pick lists sit inside the league form but belong to the GET form that reloads it.
            template_option_attrs={"form": "league-template"},
            template_key=entry.key if entry else "",
            template_entry=entry,
            **kwargs,
        )

    def get_success_url(self):
        return self.get_next_url() or super().get_success_url()

    def get_cancel_url(self):
        return self.get_next_url() or super().get_cancel_url()

    def form_valid(self, form):
        entry = self.template_entry()
        if self.request.POST.get("template") and entry is None:
            # Taken since the page loaded: a catalog league is never added twice.
            form.add_error(None, "This standard league is already in the tournament.")
            return self.form_invalid(form)
        data = form.cleaned_data
        if entry and (data["league_type"], data.get("rescue_subleague") or "") == (
            entry.league_type,
            entry.subleague,
        ):
            # Still that league (a new name or code is fine): it counts as the catalog's.
            form.instance.catalog_key = entry.key
        else:
            entry = None
        form.instance.tournament = self.tournament
        with transaction.atomic():
            response = super().form_valid(form)
            if self.object is not None and self.object.league_type == League.Type.RESCUE:
                # A Rescue league's subleague fully determines the stages it needs.
                provision_rescue_league(self.object, form.cleaned_data["rescue_subleague"])
            elif self.object is not None and entry is not None:
                provision_catalog_league(self.object, entry)  # its inspection, as ticking did
        if self.object is None:
            return response
        if wizard.on_step(self.request, self.tournament, "leagues"):
            # In the wizard, a new league counts as the Leagues step's save: carry on, as
            # Continue does (W-14).
            return redirect(wizard.page_url(self.tournament, wizard.advance(self.tournament)))
        messages.success(self.request, f"Added {self.object.abbrev}, {self.object.name}.")
        return response


class LeagueDetailView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    template_name = "league/detail.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        if self.has_staff_role:
            choice.keep_english(self.request)  # the workspace is not translated yet
        # Visitors and people below the committee first see the league's schedule and its
        # published results; this league's committee, hosts and admins keep the workspace.
        # Judged by capabilities in THIS league: another sport's committee gets the public view.
        ctx["public_view"] = Cap.LEAGUE_CONFIGURE not in self.staff.caps(self.league)
        if ctx["public_view"]:
            # The Schedule panel: the league's items on the read-only calendar (#178).
            url = reverse("tournament:public_calendar", kwargs={"slug": self.tournament.slug})
            ctx["public_calendar"] = page_context(
                self.tournament, f"{url}?{urlencode({'league': self.league.abbrev})}"
            )
        elif Cap.SCHEDULE_VIEW in self.staff.caps(self.league):
            ctx["league_calendar_html"] = self._calendar_html()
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
            else fixture_summaries(stages, with_changes=False)
        )
        can_schedule_edit = Cap.SCHEDULE_EDIT in self.staff.caps(self.league)
        ctx["tools"] = league_tool_links(
            SPORTS_BY_KEY[self.league.league_type],
            self.staff.caps(self.league),
            slug=self.tournament.slug,
            league=self.league,
            # The public view keeps its schedule and standings panels, not the open tools.
            open_tools=not ctx["public_view"],
        )
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
            # The row's one plain link: next round, Advance or Final ranking (the engine).
            stage.next_step = stage_step(todo_items, stage, self.staff)
        # The Advance CTA needs schedule rights; skip its standings compute for everyone else.
        if can_schedule_edit:
            for stage, nxt in pairwise(stages):
                if stage.league_app != "soccer" or nxt.league_app != "soccer":
                    continue
                stage.advance_state = advance_state(nxt)
                stage.advance_target_pk = nxt.pk
                stage.advance_target_name = nxt.name
        ctx["stages"] = stages
        names = {stage.name for stage in stages}
        ctx["rescue_stage_picks"] = [
            (stage_type, free_stage_name(name, names)) for stage_type, name in ADDABLE_STAGES
        ]
        # Suggested formats are soccer stage plans; Rescue provisions its own stages.
        if (
            Cap.LEAGUE_CONFIGURE in self.staff.caps(self.league)
            and not stages
            and self.league.league_type == League.Type.SOCCER
        ):
            ctx.update(self._format_suggestions_context())
        self._add_todo(ctx, todo_ctx, todo_items)

        # The standings panel: for visitors and people below the committee the stage being
        # played (else the last completed one), published only; for staff the latest stage
        # that has matches.
        if ctx["public_view"]:
            featured = self._public_featured(stages, ctx)
        else:
            featured = next((s for s in reversed(stages) if s.fixture_summary), None)
        if featured is not None:
            ctx["featured_stage"] = featured
            if featured.stage_type == STAGE_TYPE_SINGLE_ELIM:
                ctx.update(final_ranking_context(self.league, self.staff.caps(self.league)))
                featured_ranking = ranking.final_ranking(featured)
                # Internal until the final ranking is published (S08b): the panel says so.
                if not ctx["final_visible"]:
                    ctx["ranking_hidden"] = featured_ranking.has_results
                else:
                    featured_ranking = place_overrides.apply_to_ranking(
                        featured_ranking,
                        place_overrides.shown_for(featured, self.staff.caps(self.league)),
                    )
                    ctx["featured_ranking"] = (
                        featured_ranking if featured_ranking.has_results else None
                    )
                    ctx["final_ready"] = bool(featured_ranking.complete and featured is stages[-1])
                ctx["unpublished_ranking_change"] = (
                    ctx["can_publish_overall"]
                    and featured is stages[-1]
                    and place_overrides.unpublished_change(self.league, featured.pk)
                )
            else:
                ctx["featured_standings_rows"] = place_overrides.apply_to_standings(
                    standings.compute(featured),
                    place_overrides.shown_for(featured, self.staff.caps(self.league)),
                )
                ctx.update(
                    counted_note_context(
                        self.league.goal_diff_cap if self.league.league_type == "soccer" else None,
                        self.league,
                    )
                )

        # "Up next" is for matches still to start: one whose start has passed is not upcoming,
        # even while unreported (PUB-070); a match without a start time stays, listed last.
        now = timezone.now()
        queue = Match.objects.filter(
            Q(scheduled_start__isnull=True) | Q(scheduled_start__gt=now),
            stage__league=self.league,
            status=Match.Status.SCHEDULED,
            is_bye=False,
        )
        # Internal matches are for schedule editors; a viewer sees the published ones (Q6).
        is_staff = Cap.SCHEDULE_EDIT in self.staff.caps(self.league)
        if is_staff:
            upcoming = list(
                queue.select_related("home_team", "away_team", "field", "stage").order_by(
                    F("scheduled_start").asc(nulls_last=True), "stage__order", "sequence"
                )[:UPCOMING_MATCHES_LIMIT]
            )
            public_queue = None
        else:
            # The page is public: only published matches, as published (the snapshot), so the
            # order is made here. Staff see the working values.
            public_queue = [
                m
                for m in published_view(
                    # The working status is not filtered on: a cancel is public only once
                    # published, so the filter waits for the published version (P-4).
                    Match.objects.filter(stage__league=self.league, is_bye=False)
                    .exclude(status__in=Match.REPORTED_STATUSES)
                    .published()
                    .select_related("home_team", "away_team", "field", "stage")
                )
                if m.status == Match.Status.SCHEDULED
                and (m.scheduled_start is None or m.scheduled_start > now)
            ]
            public_queue.sort(
                key=lambda m: (
                    m.scheduled_start is None,
                    m.scheduled_start or _EPOCH,
                    m.stage.order,
                    m.sequence,
                )
            )
            upcoming = public_queue[:UPCOMING_MATCHES_LIMIT]
        ctx["upcoming_matches"] = upcoming
        # Stage tags on each row are noise unless the queue spans several stages.
        ctx["upcoming_multistage"] = len({m.stage_id for m in upcoming}) > 1
        if is_staff:
            ctx["upcoming_total"] = queue.count()
        else:
            ctx["upcoming_total"] = len(public_queue)
        return ctx

    def _calendar_html(self):
        """The calendar component cut to this league (``league_only``): its matches or runs and
        its calendar items, editable as the caller's rights allow. An embed: the league page
        owns the URL."""
        data = league_only(build_calendar_data(self.tournament, self.staff), self.league.pk)
        calendar = app_page_context(
            self.tournament,
            self.staff,
            QueryDict(),
            self.request.get_full_path(),
            data=data,
            compact=True,
        )
        return mark_safe(
            render_to_string(
                "calendar/_component.html",
                {**calendar, "tournament": self.tournament, "embed_league": self.league.pk},
                request=self.request,
            )
        )

    def _public_featured(self, stages, ctx):
        """The soccer stage whose table the public league page shows: the last stage once the
        final ranking is published and that stage is fully reported, else the stage being
        played when it has a reported match, else the last one that has (standings are never
        gated by visibility, ``core.visibility``); a rescue league only says whether it has
        published rounds or an Overall ranking, for the link to its full standings."""
        if self.league.league_type == League.Type.RESCUE:
            ctx["rescue_published"] = overall_published(self.league) or bool(
                published_stages([self.league])[self.league.pk]
            )
            return None
        # A stage added after the final ranking was published is not the final ranking: as on
        # the full standings page, the last stage must be played out (every Swiss round too).
        last = stages[-1] if stages else None
        if (
            last is not None
            and last.fixture_summary is not None
            and last.fixture_summary.is_complete
            and final_ranking_published(self.league)
        ):
            ctx["final_ranking_shown"] = True
            return last
        reported_ids = set(
            Match.objects.filter(
                stage__league=self.league, is_bye=False, status__in=Match.REPORTED_STATUSES
            ).values_list("stage_id", flat=True)
        )
        shown = [s for s in stages if s.pk in reported_ids]
        current = run_state.current_stage_for_league(self.league)
        if current is not None and current.pk in reported_ids:
            return next(s for s in shown if s.pk == current.pk)
        return shown[-1] if shown else None

    def _format_suggestions_context(self) -> dict:
        inputs = format_suggestion_inputs(self.league)
        if inputs["n_teams"] < 2:
            return {}
        available = inputs["available_minutes"]
        return {
            "format_suggestions": suggest_formats(**inputs),
            "format_inputs": inputs,
            "format_capacity": available and format_minutes(available * inputs["n_fields"]),
            "format_slot": format_minutes(inputs["slot_minutes"]),
        }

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


class LeagueUpdateView(
    TournamentLockedPostMixin,
    NextUrlMixin,
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    _LeagueFormMixin,
    UpdateView,
):
    required_caps = Cap.LEAGUE_CONFIGURE

    def get_object(self, queryset=None):
        # The code as the page was opened: the form may change it on the instance.
        self._opened_abbrev = self.league.abbrev
        return self.league

    def get_form_kwargs(self):
        # A league in use keeps its code (LF-016): the same test that keeps the league picker
        # (LeagueSelectView) from removing it.
        used = _with_usage(League.objects.filter(pk=self.league.pk)).get()
        return {**super().get_form_kwargs(), "in_use": _in_use(used)}

    def form_valid(self, form):
        try:
            response = super().form_valid(form)
        except MatchCodeTaken as taken:  # the rename rolled back with the save
            form.add_error("abbrev", str(taken))
            return self.form_invalid(form)
        if response.status_code == 302 and wizard.on_step(
            self.request, self.tournament, wizard.WALK, league=self._opened_abbrev
        ):
            # In the wizard's league walk, saving goes on to the next league (S5). A changed
            # code is followed first, so the cursor does not lose its place.
            wizard.go(self.tournament, wizard.Position(wizard.WALK, self.object.abbrev))
            return redirect(wizard.page_url(self.tournament, wizard.advance(self.tournament)))
        return response

    def get_success_url(self):
        # A changed code moves the league page: ``next`` may point at the old one.
        if self.object.abbrev == self._opened_abbrev and (next_url := self.get_next_url()):
            return next_url
        return super().get_success_url()

    def get_cancel_url(self):
        return self.get_next_url() or self.url(
            "tournament:league_detail", abbrev=self._opened_abbrev
        )

    def get_form_title(self):
        return f"Edit {self.object.abbrev}"


class LeagueDeleteView(NextUrlMixin, CapabilityRequiredMixin, LeagueScopedMixin, ConfirmDeleteView):
    """Delete a league without data; one with setup (stages, ...) is confirmed first, listing it.

    The same rules as unticking on the picker: ``_in_use`` refuses, ``_setup_summary`` asks.
    """

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    template_name = "league/confirm_delete.html"
    submit_label = "Delete league"

    def get_object(self, queryset=None):
        return self.league

    def get_confirm_heading(self):
        return f"Delete league: {self.object.abbrev} — {self.object.name}"

    def get_context_data(self, **kwargs):
        return super().get_context_data(setup=_setup_summary(self.object), **kwargs)

    def check_deletable(self):
        # Runs under the league row lock (ConfirmDeleteView), so no team arrives before the
        # cascade.
        reason = _in_use(_with_usage(League.objects.filter(pk=self.object.pk)).get())
        if reason:
            return f"{reason} A league can be deleted only while it has none of these."
        return None

    def ask_first(self):
        # Under the same locks as the delete, so setup added mid-click is still asked about.
        return self.request.POST.get("confirm") != "1" and bool(_setup_summary(self.object))

    def get_success_url(self):
        # ``next``: opened from Choose leagues or a sport overview, the user goes back there.
        return self.get_next_url() or reverse(
            "tournament:league_select", kwargs={"slug": self.tournament.slug}
        )

    def get_cancel_url(self):
        return self.get_next_url() or self.url("tournament:league_detail")


class LeagueReorderView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, _LeagueOrderMixin, ReorderMixin, View
):
    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE


@dataclass
class _PickerRow:
    """One catalog league on the picker, with the tournament's matching league if any."""

    entry: CatalogLeague
    league: League | None = None
    # Why the box cannot be changed: the league is in use, or its name is taken.
    blocked: str = ""
    checked: bool = False

    @property
    def disabled(self) -> bool:
        return not self.entry.selectable or bool(self.blocked)

    @property
    def addable(self) -> bool:
        """Whether Add league may create this catalog league: selectable, not there, name free."""
        return self.entry.selectable and self.league is None and not self.blocked

    @property
    def note(self) -> str:
        """Why the box is locked, shown under it."""
        if self.league is not None and not self.entry.selectable:
            return "Edit or delete this league in the list of leagues."
        return self.blocked

    @property
    def also_called(self) -> str:
        """Other names for this league, shown beside the catalog name (never matched)."""
        return ", ".join(self.entry.also_called)

    @property
    def abbrev(self) -> str:
        return self.league.abbrev if self.league else self.entry.abbrev

    @property
    def name(self) -> str:
        return self.league.name if self.league else self.entry.name


def _in_use(league) -> str:
    """Why unticking ``league`` must not delete it ("" when nothing hangs off it).

    Only data counts: teams, stage entries, matches played or set up, Rescue runs and
    designed Rescue maps. Stages that were provisioned or planned but hold none of those
    do not, and go with the league.
    """
    counts = [
        (league.team_count, "team", "teams"),
        (league.entry_count, "team in a stage", "teams in a stage"),
        (league.match_count, "match", "matches"),
        (league.run_count, "Rescue run", "Rescue runs"),
        (league.map_count, "Rescue map", "Rescue maps"),
    ]
    parts = [f"{n} {one if n == 1 else many}" for n, one, many in counts if n]
    return f"In use: {', '.join(parts)}." if parts else ""


#: What a wizard or hand-built league can carry besides data: (accessor, singular, plural).
_SETUP_PARTS = [
    ("stages", "stage", "stages"),
    ("fields", "field", "fields"),
    ("referee_eligibilities", "referee eligibility", "referee eligibilities"),
    ("schedule_overrides", "schedule override", "schedule overrides"),
    ("roles", "role", "roles"),
    ("team_events", "calendar item", "calendar items"),
    ("documents", "document", "documents"),
    ("cabinet_files", "cabinet file", "cabinet files"),
]


def _setup_summary(league) -> list[str]:
    """What unticking ``league`` would take with it besides data, e.g. ``["3 stages"]`` (V5-4)."""
    parts = []
    for accessor, one, many in _SETUP_PARTS:
        if accessor == "stages" and league.league_type == League.Type.RESCUE:
            continue  # the two stages every Rescue league is provisioned with
        related = getattr(league, accessor, None)
        if related is None:
            continue
        n = related.count() if hasattr(related, "count") else 1
        if n:
            parts.append(f"{n} {one if n == 1 else many}")
    return parts


def _with_usage(leagues):
    """Annotate what makes a league "in use" (see ``_in_use``)."""
    # A bracket planned ahead has match rows with no team in them: not data yet.
    planned = Q(
        stages__matches__status=Match.Status.SCHEDULED,
        stages__matches__is_bye=False,
        stages__matches__home_team__isnull=True,
        stages__matches__away_team__isnull=True,
    )

    # Use one subquery per count. A single join would pair each team with
    # every stage entry and match on each dashboard visit.
    def count_rows(path, *, where=None):
        league = League.objects.filter(pk=OuterRef("pk")).values("pk")
        return league.annotate(total=Count(path, filter=where)).values("total")

    return leagues.annotate(
        team_count=count_rows("teams"),
        entry_count=count_rows("stages__entries"),
        match_count=count_rows("stages__matches", where=~planned),
        run_count=count_rows("stages__rescue_runs"),
        map_count=count_rows("stages__rescue_maps"),
    )


def _picker_rows(tournament, ticked=None) -> tuple[list[_PickerRow], list[League]]:
    """Catalog rows plus the tournament's leagues that match no catalog entry.

    A league matches an entry by its ``catalog_key``, or failing that by its name or a
    retired name (ignoring case, see ``core.league_catalog``), or last by the entry's
    code, so a hand-made "Soccer Open" still counts as Soccer Vision.
    ``ticked`` (submitted abbrevs) overrides the stored state of free rows.
    """
    leagues = list(_with_usage(tournament.leagues.all()).order_by("order", "name"))
    by_abbrev = {league.abbrev.upper(): league for league in leagues}
    by_name = {league.name.casefold(): league for league in leagues}
    # Rescue, OnStage, Soccer: the order disciplines are listed in everywhere (2026-11-04).
    rank = {"rescue": 0, "onstage": 1, "soccer": 2}
    rows = [
        _PickerRow(entry)
        for entry in sorted(CATALOG, key=lambda e: rank.get(e.league_type, len(rank)))
    ]
    claimed = set()
    # Strongest evidence first, so a weaker match of an earlier entry cannot steal a league.
    by_key = {league.catalog_key: league for league in leagues if league.catalog_key}
    matchers = (
        lambda row: by_key.get(row.entry.key),
        lambda row: next(
            (
                league
                for league in leagues
                if catalog_entry_by_name(league.name, league.league_type) is row.entry
            ),
            None,
        ),
        lambda row: by_abbrev.get(row.entry.abbrev),
    )
    for match in matchers:
        for row in rows:
            league = match(row)
            if row.league is None and league is not None and league.pk not in claimed:
                row.league = league
                claimed.add(league.pk)
    for row in rows:
        if row.league is not None:
            row.blocked = _in_use(row.league)
        else:
            taken = by_abbrev.get(row.entry.abbrev) or by_name.get(row.entry.name.casefold())
            if taken is not None:
                row.blocked = f"{taken.abbrev} ({taken.name}) already uses this name or abbrev."
        row.checked = row.league is not None
        if ticked is not None and not row.disabled:
            row.checked = row.entry.abbrev in ticked
    custom = [league for league in leagues if league.pk not in claimed]
    return rows, custom


class LeagueSelectView(CapabilityRequiredMixin, TemplateView):
    """The tournament's leagues (reorder, edit, delete, add) and the catalog picker; in the setup
    wizard's Leagues step the picker and the own leagues only. Tick leagues to create them and
    untick unused leagues to remove them.

    Disabled rows (other apps, leagues in use, taken names) never change, so a
    tampered POST for them is ignored.

    Disabled boxes are never posted, so the form also posts the pks of the
    leagues it showed (``shown``) and of those whose box was enabled
    (``removable``). Only a removable league missing from the ticks is
    deleted: one locked when the page loaded, or added since, is kept.
    """

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    template_name = "league/select.html"

    def _template_ticks(self) -> set[str] | None:
        """In the wizard, a tournament without leagues starts with its template's leagues
        ticked (the four Soccer leagues in the standard one). Nothing is made until it is saved."""
        t = self.tournament
        if not wizard.on_step(self.request, t, "leagues") or t.leagues.exists():
            return None
        template = setup_templates.load(t.setup_template)
        if template is None:
            return None
        return {
            BY_KEY[key].abbrev
            for key in template.preticked
            if key in BY_KEY and BY_KEY[key].selectable
        } or None

    def _template_label(self) -> str:
        template = setup_templates.load(self.tournament.setup_template)
        return template.label if template else ""

    def get_context_data(self, ticked=None, errors=(), **kwargs):
        preticked = self._template_ticks() if ticked is None else None
        rows, custom = _picker_rows(self.tournament, ticked if preticked is None else preticked)
        picker = CatalogLeaguePicker(
            choices=[(row.entry.abbrev, row) for row in rows], label="Leagues"
        )
        wizard_mode = wizard.on_step(self.request, self.tournament, "leagues")
        manage = not self.tournament.is_archived
        leagues = managed_leagues(self.tournament)
        own = {league.pk for league in custom}
        for league in leagues:
            league.custom = league.pk in own
        if wizard_mode:
            # The picker changes the catalog leagues it can tick; the rest are managed here.
            locked = {row.league.pk for row in rows if row.league and not row.entry.selectable}
            leagues = [league for league in leagues if league.custom or league.pk in locked]
        return super().get_context_data(
            rows=rows,
            leagues=leagues,
            manage_leagues=manage,
            custom_leagues=custom,
            league_picker=picker.render(
                "leagues", [row.entry.abbrev for row in rows if row.checked]
            ),
            errors=list(errors),
            wizard_mode=wizard_mode,
            wizard_preticked=bool(preticked),
            template_label=self._template_label() if preticked else "",
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        ticked = set(request.POST.getlist("leagues"))
        shown = set(request.POST.getlist("shown"))
        removable = set(request.POST.getlist("removable"))
        confirm = []
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                rows = [row for row in _picker_rows(self.tournament)[0] if row.entry.selectable]
                errors = [
                    f"Can't add {row.entry.name}: {row.blocked}"
                    for row in rows
                    if row.entry.abbrev in ticked and row.league is None and row.blocked
                ]
                if not errors:
                    if request.POST.get("confirm_removal") != "1":
                        confirm = self._removal_to_confirm(rows, ticked, shown, removable)
                    if not confirm:
                        removed, kept, unseen = self._delete_unticked(
                            rows, ticked, shown, removable
                        )
                        added = self._create_ticked(rows, ticked)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        except IntegrityError:
            errors = ["Another change to these leagues just happened. Check them and try again."]
        if errors:
            return self.render_to_response(self.get_context_data(ticked=ticked, errors=errors))
        if confirm:
            return self.render_to_response(
                self.get_context_data(ticked=ticked, removal_confirm=confirm)
            )
        changes = [
            f"{verb} {', '.join(abbrevs)}."
            for verb, abbrevs in (("Added", added), ("Removed", removed))
            if abbrevs
        ]
        if changes:
            messages.success(request, " ".join(changes))
        warnings = [
            f"Kept {', '.join(abbrevs)}: {reason} since the page loaded."
            for abbrevs, reason in ((kept, "in use"), (unseen, "added"))
            if abbrevs
        ]
        for warning in warnings:
            messages.warning(request, warning)
        if not changes and not warnings:
            messages.info(request, "No changes to the leagues.")
        if wizard.on_step(request, self.tournament, "leagues"):
            # In the wizard, saving goes on: to the settings of the first ticked league.
            return redirect(wizard.page_url(self.tournament, wizard.advance(self.tournament)))
        return redirect("tournament:league_select", slug=self.tournament.slug)

    def _removal_to_confirm(self, rows, ticked, shown, removable):
        """The unticked leagues that carry setup (stages, eligibilities, ...) and would be
        deleted: ``[(league, [what goes, ...]), ...]``. They need the host's confirmation."""
        out = []
        for row in rows:
            league = row.league
            if (
                league is None
                or row.entry.abbrev in ticked
                or str(league.pk) not in shown
                or str(league.pk) not in removable
                or row.blocked
            ):
                continue
            parts = _setup_summary(league)
            if parts:
                out.append((league, parts))
        return out

    def _delete_unticked(self, rows, ticked, shown, removable):
        """Delete the leagues the host unticked.

        Returns the abbrevs removed, kept because they are in use, and kept
        because the page never showed them (created since it loaded).
        """
        removed, kept, unseen = [], [], []
        for row in rows:
            if row.league is None or row.entry.abbrev in ticked:
                continue
            pk = str(row.league.pk)
            if pk not in shown:
                unseen.append(row.league.abbrev)
                continue
            # A box locked when the page loaded could not be unticked.
            if pk not in removable:
                continue
            if row.blocked:
                kept.append(row.league.abbrev)
                continue
            # Lock the row, then recount: as in LeagueDeleteView, a team added
            # since the counts were read must stop the delete.
            if not list(League.objects.select_for_update().filter(pk=row.league.pk)):
                continue
            league = _with_usage(League.objects.filter(pk=row.league.pk)).get()
            if _in_use(league):
                kept.append(league.abbrev)
            else:
                league.delete()
                removed.append(league.abbrev)
        return removed, kept, unseen

    def _create_ticked(self, rows, ticked) -> list[str]:
        """Append newly ticked leagues after the existing ones, in catalog order."""
        new = [row.entry for row in rows if row.league is None and row.entry.abbrev in ticked]
        create_catalog_leagues(self.tournament, new)
        return [entry.abbrev for entry in new]

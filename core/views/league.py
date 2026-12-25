"""League detail / CRUD / reorder views, plus the catalog league picker."""

import datetime
import math
from collections import Counter
from fractions import Fraction
from itertools import groupby, pairwise
from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.db.models import Exists, F, Max, OuterRef, Q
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

from core.archive_views import TournamentLockedPostMixin
from core.calendar.component import app_page_context
from core.calendar.hours import TournamentHours, tournament_days
from core.calendar.page import build_calendar_data, league_only
from core.calendar.public import page_context
from core.forms.league import CatalogLeaguePicker, LeagueForm
from core.league_apps import sport_app
from core.league_catalog import CatalogLeague
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
)
from core.models import Field, League, Stage, StageEntry
from core.names import free_name, spaced
from core.roles import Cap
from core.setup import wizard
from core.setup.apply_template import STANDARD_LABEL
from core.setup.league_picker import PickerRow, picker_rows, save_leagues, template_ticks
from core.setup.leagues import in_use, setup_summary
from core.setup.todo import TodoContext, build_panel, league_todo, next_step, stage_step
from core.sports import SPORTS_BY_KEY, league_tool_links
from core.views.ordering import ReorderMixin
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.web.nav import NextUrlMixin
from rescue.league_provisioning import ADDABLE_STAGES
from rescue.publishing import overall_published, published_stages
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
from soccer.stages.summary import fixture_summaries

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


class LeagueListRedirect(PublicOrMemberMixin, View):
    def get(self, request, **kwargs):
        return redirect("tournament:dashboard", slug=self.tournament.slug)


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
        return reverse("tournament:dashboard", kwargs={"slug": self.tournament.slug})


class LeagueCreateView(
    NextUrlMixin,
    TournamentLockedPostMixin,
    CapabilityRequiredMixin,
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
    def template_rows(self) -> list[PickerRow]:
        """The catalog leagues the template drop-down offers (on POST, read under the lock)."""
        sport = self._sport()
        rows = picker_rows(self.tournament)[0]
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
        last = self.tournament.leagues.aggregate(last=Max("order"))["last"] or 0
        form.instance.order = last + 1
        with transaction.atomic():
            response = super().form_valid(form)
            if self.object is not None:
                sport_app(self.object.league_type).provision(
                    self.object, entry=entry, subleague=data.get("rescue_subleague")
                )
        if self.object is None:
            return response
        if wizard.on_step(self.request, self.tournament, "leagues"):
            # In the wizard, a new league counts as the Leagues step's save: carry on, as
            # Continue does.
            return redirect(wizard.page_url(self.tournament, wizard.advance(self.tournament)))
        messages.success(self.request, f"Added {self.object.abbrev}, {self.object.name}.")
        return response


class LeagueDetailView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    template_name = "league/detail.html"

    @cached_property
    def caps(self):
        """The caller's capabilities in THIS league: another sport's committee gets the public
        view."""
        return self.staff.caps(self.league)

    @cached_property
    def public_view(self) -> bool:
        """Visitors and people below the committee first see the league's schedule and its
        published results; this league's committee, hosts and admins keep the workspace."""
        return Cap.LEAGUE_CONFIGURE not in self.caps

    def get_context_data(self, **kwargs):
        todo_ctx = TodoContext.load(self.tournament, staff=self.staff, leagues=[self.league])
        todo_items = league_todo(self.league, ctx=todo_ctx)
        stages = self._stages(todo_ctx, todo_items)
        names = [stage.name for stage in stages]
        max_length = Stage._meta.get_field("name").max_length
        return super().get_context_data(
            public_view=self.public_view,
            tools=league_tool_links(
                SPORTS_BY_KEY[self.league.league_type],
                self.caps,
                slug=self.tournament.slug,
                league=self.league,
                # The public view keeps its schedule and standings panels, not the open tools.
                open_tools=not self.public_view,
            ),
            stages=stages,
            rescue_stage_picks=[
                (stage_type, free_name(names, name, max_length, spaced))
                for stage_type, name in ADDABLE_STAGES
            ],
            **self._calendar_panel(),
            **self._format_suggestions(stages),
            **self._todo_panel(todo_ctx, todo_items),
            **self._standings_panel(stages),
            **self._up_next_panel(),
            **kwargs,
        )

    def _stages(self, todo_ctx, todo_items) -> list:
        """The league's stages with what their rows show: progress, the Advance state and the
        one plain link."""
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
        summaries = (
            todo_ctx.data["soccer"].summaries
            if "soccer" in todo_ctx.data
            else fixture_summaries(stages, with_changes=False)
        )
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
            # The row's one plain link: next round, Advance or Final ranking (the engine).
            stage.next_step = stage_step(todo_items, stage, self.staff)
        # The Advance CTA needs schedule rights; skip its standings compute for everyone else.
        if Cap.SCHEDULE_EDIT in self.caps:
            for stage, nxt in pairwise(stages):
                if stage.league_app != "soccer" or nxt.league_app != "soccer":
                    continue
                stage.advance_state = advance_state(nxt)
                stage.advance_target_pk = nxt.pk
                stage.advance_target_name = nxt.name
        return stages

    def _calendar_panel(self) -> dict:
        if self.public_view:
            # The league's items on the read-only calendar.
            url = reverse("tournament:public_calendar", kwargs={"slug": self.tournament.slug})
            query = urlencode({"league": self.league.abbrev})
            return {"public_calendar": page_context(self.tournament, f"{url}?{query}")}
        if Cap.SCHEDULE_VIEW not in self.caps:
            return {}
        # The calendar component cut to this league (``league_only``): its matches or runs and
        # its calendar items, editable as the caller's rights allow. An embed: the league page
        # owns the URL.
        calendar = app_page_context(
            self.tournament,
            self.staff,
            QueryDict(),
            self.request.get_full_path(),
            data=league_only(build_calendar_data(self.tournament, self.staff), self.league.pk),
            compact=True,
        )
        html = render_to_string(
            "calendar/_component.html",
            {**calendar, "tournament": self.tournament, "embed_league": self.league.pk},
            request=self.request,
        )
        return {"league_calendar_html": mark_safe(html)}

    def _format_suggestions(self, stages) -> dict:
        """Suggested formats are soccer stage plans; Rescue provisions its own stages."""
        if self.public_view or stages or self.league.league_type != League.Type.SOCCER:
            return {}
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

    def _todo_panel(self, todo_ctx, todo_items) -> dict:
        """The "To do" panel (staff only) and the one Next step for the bottom bar."""
        if not self.staff.has_role:
            return {"todo_panel": None, "todo_next": None}
        archived = self.tournament.is_archived
        return {
            "todo_panel": build_panel(
                todo_items,
                staff=self.staff,
                now=todo_ctx.now,
                started=todo_ctx.now >= todo_ctx.event_start,
                read_only=archived,
            ),
            "todo_archived": archived,
            "todo_next": None if archived else next_step(todo_items, self.staff),
        }

    def _standings_panel(self, stages) -> dict:
        """For visitors and people below the committee the stage being played (else the last
        completed one), published only; for staff the latest stage that has matches."""
        if self.public_view:
            if self.league.league_type == League.Type.RESCUE:
                # Only whether it has published rounds or an Overall ranking, for the link to
                # its full standings.
                published = overall_published(self.league) or bool(
                    published_stages([self.league])[self.league.pk]
                )
                return {"rescue_published": published}
            featured, final = self._public_featured(stages)
        else:
            featured, final = next((s for s in reversed(stages) if s.fixture_summary), None), False
        if featured is None:
            return {}
        ctx = {"featured_stage": featured, "final_ranking_shown": final}
        if featured.stage_type != STAGE_TYPE_SINGLE_ELIM:
            return {
                **ctx,
                "featured_standings_rows": place_overrides.apply_to_standings(
                    standings.compute(featured), place_overrides.shown_for(featured, self.caps)
                ),
                **counted_note_context(self.league),
            }
        ctx |= final_ranking_context(self.league, self.caps)
        last = featured is stages[-1]
        ctx["unpublished_ranking_change"] = (
            ctx["can_publish_overall"]
            and last
            and place_overrides.unpublished_change(self.league, featured.pk)
        )
        final_ranking = ranking.final_ranking(featured)
        # Internal until the final ranking is published: the panel says so.
        if not ctx["final_visible"]:
            return {**ctx, "ranking_hidden": final_ranking.has_results}
        final_ranking = place_overrides.apply_to_ranking(
            final_ranking, place_overrides.shown_for(featured, self.caps)
        )
        return {
            **ctx,
            "featured_ranking": final_ranking if final_ranking.has_results else None,
            "final_ready": last and featured.fixture_summary.is_complete,
        }

    def _public_featured(self, stages) -> tuple[Stage | None, bool]:
        """The soccer stage whose table the public league page shows, and whether it is the
        final ranking: the last stage once the final ranking is published and that stage is
        fully reported, else the stage being played when it has a reported match, else the last
        one that has (standings are never gated by visibility, ``core.visibility``)."""
        # A stage added after the final ranking was published is not the final ranking: as on
        # the full standings page, the last stage must be played out (every Swiss round too).
        last = stages[-1] if stages else None
        if (
            last is not None
            and last.fixture_summary is not None
            and last.fixture_summary.is_complete
            and final_ranking_published(self.league)
        ):
            return last, True
        reported_ids = set(
            Match.objects.filter(
                stage__league=self.league, is_bye=False, status__in=Match.REPORTED_STATUSES
            ).values_list("stage_id", flat=True)
        )
        shown = [s for s in stages if s.pk in reported_ids]
        current = run_state.current_stage_for_league(self.league)
        if current is not None and current.pk in reported_ids:
            return next(s for s in shown if s.pk == current.pk), False
        return (shown[-1] if shown else None), False

    def _up_next_panel(self) -> dict:
        """The matches still to start: one whose start has passed is not upcoming, even while
        unreported; a match without a start time stays, listed last."""
        now = timezone.now()
        league_matches = Match.objects.filter(
            stage__league=self.league, is_bye=False
        ).select_related("home_team", "away_team", "field", "stage")
        # Internal matches are for schedule editors, who see the working values.
        if Cap.SCHEDULE_EDIT in self.caps:
            queue = league_matches.filter(
                Q(scheduled_start__isnull=True) | Q(scheduled_start__gt=now),
                status=Match.Status.SCHEDULED,
            )
            upcoming = list(
                queue.order_by(
                    F("scheduled_start").asc(nulls_last=True), "stage__order", "sequence"
                )[:UPCOMING_MATCHES_LIMIT]
            )
            total = queue.count()
        else:
            # The page is public: only published matches, as published (the snapshot), so the
            # order is made here.
            queue = [
                m
                for m in published_view(
                    # The working status is not filtered on: a cancel is public only once
                    # published, so the filter waits for the published version.
                    league_matches.exclude(status__in=Match.REPORTED_STATUSES).published()
                )
                if m.status == Match.Status.SCHEDULED
                and (m.scheduled_start is None or m.scheduled_start > now)
            ]
            queue.sort(
                key=lambda m: (
                    m.scheduled_start is None,
                    m.scheduled_start or _EPOCH,
                    m.stage.order,
                    m.sequence,
                )
            )
            upcoming = queue[:UPCOMING_MATCHES_LIMIT]
            total = len(queue)
        return {
            "upcoming_matches": upcoming,
            # Stage tags on each row are noise unless the queue spans several stages.
            "upcoming_multistage": len({m.stage_id for m in upcoming}) > 1,
            "upcoming_total": total,
        }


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
        # A league in use keeps its code: the same test that keeps the league picker
        # (LeagueSelectView) from removing it.
        return {**super().get_form_kwargs(), "in_use": in_use(self.league)}

    def form_valid(self, form):
        try:
            response = super().form_valid(form)
        except MatchCodeTaken as taken:  # the rename rolled back with the save
            form.add_error("abbrev", str(taken))
            return self.form_invalid(form)
        if response.status_code == 302 and wizard.on_step(
            self.request, self.tournament, wizard.WALK, league=self._opened_abbrev
        ):
            # In the wizard's league walk, saving goes on to the next league. A changed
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

    The same rules as unticking on the picker: ``in_use`` refuses, ``setup_summary`` asks.
    """

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    template_name = "league/confirm_delete.html"
    submit_label = "Delete league"

    def get_object(self, queryset=None):
        return self.league

    def get_confirm_heading(self):
        return f"Delete league: {self.object.abbrev} — {self.object.name}"

    def get_context_data(self, **kwargs):
        return super().get_context_data(setup=setup_summary(self.object), **kwargs)

    def check_deletable(self):
        # Runs under the league row lock (ConfirmDeleteView), so no team arrives before the
        # cascade.
        reason = in_use(self.object)
        if reason:
            return f"{reason} A league can be deleted only while it has none of these."
        return None

    def ask_first(self):
        # Under the same locks as the delete, so setup added mid-click is still asked about.
        return self.request.POST.get("confirm") != "1" and bool(setup_summary(self.object))

    def get_success_url(self):
        # ``next``: opened from the dashboard or a sport overview, the user goes back there.
        return self.get_next_url() or reverse(
            "tournament:dashboard", kwargs={"slug": self.tournament.slug}
        )

    def get_cancel_url(self):
        return self.get_next_url() or self.url("tournament:league_detail")


class LeagueReorderView(TournamentLockedPostMixin, CapabilityRequiredMixin, ReorderMixin, View):
    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE

    def order_parent(self):
        return self.tournament

    def order_siblings(self):
        return self.tournament.leagues.all()


class LeagueSelectView(CapabilityRequiredMixin, TemplateView):
    """Choose catalog leagues from the dashboard or the setup wizard's Leagues step: tick leagues
    to create them, untick unused leagues to remove them (``core.setup.league_picker``). Custom
    leagues are listed read-only."""

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    template_name = "league/select.html"

    def get_context_data(self, ticked=None, **kwargs):
        on_step = wizard.on_step(self.request, self.tournament, "leagues")
        # In the wizard the template's leagues start ticked. Nothing is made until it is saved.
        preticked = template_ticks(self.tournament) if ticked is None and on_step else set()
        rows, custom = picker_rows(self.tournament, preticked or ticked)
        picker = CatalogLeaguePicker(
            choices=[(row.entry.abbrev, row) for row in rows], label="Leagues"
        )
        return super().get_context_data(
            rows=rows,
            league_picker=picker.render(
                "leagues", [row.entry.abbrev for row in rows if row.checked]
            ),
            custom_leagues=custom,
            wizard_mode=on_step,
            wizard_preticked=bool(preticked),
            template_label=STANDARD_LABEL if preticked else "",
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        ticked = set(request.POST.getlist("leagues"))
        saved = save_leagues(
            self.tournament,
            ticked=ticked,
            shown=set(request.POST.getlist("shown")),
            removable=set(request.POST.getlist("removable")),
            confirmed=request.POST.get("confirm_removal") == "1",
        )
        if saved.errors:
            return self.render_to_response(
                self.get_context_data(ticked=ticked, errors=saved.errors)
            )
        if saved.to_confirm:
            return self.render_to_response(
                self.get_context_data(ticked=ticked, removal_confirm=saved.to_confirm)
            )
        changes = [
            f"{verb} {', '.join(abbrevs)}."
            for verb, abbrevs in (("Added", saved.added), ("Removed", saved.removed))
            if abbrevs
        ]
        if changes:
            messages.success(request, " ".join(changes))
        warnings = [
            f"Kept {', '.join(abbrevs)}: {reason} since the page loaded."
            for abbrevs, reason in ((saved.kept, "in use"), (saved.unseen, "added"))
            if abbrevs
        ]
        for warning in warnings:
            messages.warning(request, warning)
        if not changes and not warnings:
            messages.info(request, "No changes to the leagues.")
        if wizard.on_step(request, self.tournament, "leagues"):
            # In the wizard, saving goes on: to the settings of the first ticked league.
            return redirect(wizard.page_url(self.tournament, wizard.advance(self.tournament)))
        return redirect("tournament:dashboard", slug=self.tournament.slug)

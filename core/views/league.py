"""League list / detail / CRUD / reorder views, plus the catalog league picker."""

import datetime
import math
from collections import Counter, defaultdict
from dataclasses import dataclass
from fractions import Fraction
from itertools import pairwise

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, Exists, F, OuterRef, Q
from django.shortcuts import redirect
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.tournament import LeagueForm
from core.league_catalog import CATALOG, CatalogLeague
from core.mixins import HostRequiredMixin, LeagueScopedMixin, PublicOrMemberMixin
from core.models import League, StageEntry, StageRound
from core.scopes import can_edit_tournament
from core.views.ordering import AppendOrderMixin, ReorderMixin, _lock, _max_order
from rescue.league_provisioning import provision_rescue_league
from soccer import standings
from soccer.format_suggestions import format_minutes, suggest_formats
from soccer.models import (
    STAGE_TYPE_ROUND_ROBIN,
    STAGE_TYPE_SINGLE_ELIM,
    STAGE_TYPE_SWISS,
    FieldAvailability,
    Match,
    ScheduleTemplate,
)
from soccer.views.advance import _advance_state

#: How many upcoming matches the league-detail "Up next" panel shows.
UPCOMING_MATCHES_LIMIT = 6

_REPORTED_STATUSES = (
    Match.Status.COMPLETED,
    Match.Status.FORFEITED,
    Match.Status.WITHDRAWN_FORFEIT,
)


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
        reported_count=sum(row["status"] in _REPORTED_STATUSES for row in played),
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


def _window_minutes(starts_at, ends_at) -> int:
    day = datetime.date.min
    span = datetime.datetime.combine(day, ends_at) - datetime.datetime.combine(day, starts_at)
    return int(span.total_seconds() // 60)


def format_suggestion_inputs(league) -> dict:
    """``suggest_formats`` kwargs for ``league``, sized by the fields that may host it.

    Field time is summed from every availability window, as auto-placement reads them;
    other leagues sharing a field are not subtracted. The slot is rounded up to whole
    minutes because auto-placement starts matches on the minute.
    """
    tournament = league.tournament
    fields = tournament.fields.filter(Q(leagues__isnull=True) | Q(leagues=league))
    windows = FieldAvailability.objects.filter(field__in=fields.values("pk"))
    minutes_by_field = Counter()
    for field_id, starts_at, ends_at in windows.values_list("field_id", "starts_at", "ends_at"):
        minutes_by_field[field_id] += _window_minutes(starts_at, ends_at)
    total = sum(minutes_by_field.values())
    n_fields = len(minutes_by_field)
    template = ScheduleTemplate.objects.filter(tournament=tournament).first() or ScheduleTemplate()
    slot = template.default_match_duration + template.break_between_matches
    return {
        "n_teams": league.teams.count(),
        "n_fields": n_fields,
        # Exact, so available_minutes * n_fields gives back the summed total.
        "available_minutes": Fraction(total, n_fields) if total else None,
        "slot_minutes": math.ceil(slot.total_seconds() / 60),
        "third_place_match": tournament.has_third_place_match,
    }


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

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "tournament": self.tournament}

    def get_success_url(self):
        return self.url("tournament:league_detail", abbrev=self.object.abbrev)

    def get_cancel_url(self):
        return reverse("tournament:league_list", kwargs={"slug": self.tournament.slug})


class LeagueCreateView(
    HostRequiredMixin, _LeagueOrderMixin, AppendOrderMixin, _LeagueFormMixin, CreateView
):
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
        can_edit = can_edit_tournament(self.request.user, self.tournament)
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
            stage.can_generate_next = False
        # The Advance CTA is host-only; skip its standings compute for everyone else.
        if can_edit:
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
        ctx["can_edit"] = can_edit
        # Suggested formats are soccer stage plans; Rescue provisions its own stages.
        if can_edit and not stages and self.league.league_type == League.Type.SOCCER:
            ctx.update(self._format_suggestions_context())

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


class LeagueUpdateView(HostRequiredMixin, LeagueScopedMixin, _LeagueFormMixin, UpdateView):
    def get_object(self, queryset=None):
        return self.league

    def get_form_title(self):
        return f"Edit {self.object.abbrev}"


class LeagueDeleteView(HostRequiredMixin, LeagueScopedMixin, ConfirmDeleteView):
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


class LeagueReorderView(HostRequiredMixin, _LeagueOrderMixin, ReorderMixin, View):
    pass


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
    def note(self) -> str:
        """Why the box is locked, shown under it."""
        if self.league is not None and not self.entry.selectable:
            return "Can't be changed here yet. Edit or delete it from the league list."
        return self.blocked

    @property
    def abbrev(self) -> str:
        return self.league.abbrev if self.league else self.entry.abbrev

    @property
    def name(self) -> str:
        return self.league.name if self.league else self.entry.name


def _in_use(league) -> str:
    """Why unticking ``league`` must not delete it ("" when nothing hangs off it)."""
    counts = [
        (league.team_count, "team(s)"),
        (league.stage_count, "stage(s)"),
        (league.field_count, "field(s)"),
    ]
    parts = [f"{n} {noun}" for n, noun in counts if n]
    return f"In use: {', '.join(parts)}." if parts else ""


def _with_usage(leagues):
    return leagues.annotate(
        team_count=Count("teams", distinct=True),
        stage_count=Count("stages", distinct=True),
        field_count=Count("fields", distinct=True),
    )


def _picker_rows(tournament, ticked=None) -> tuple[list[_PickerRow], list[League]]:
    """Catalog rows plus the tournament's leagues that match no catalog entry.

    A league matches an entry by abbrev, or failing that by name (ignoring
    case), so a hand-made "Soccer Open" with another abbrev still counts.
    ``ticked`` (submitted abbrevs) overrides the stored state of free rows.
    """
    leagues = list(_with_usage(tournament.leagues.all()).order_by("order", "name"))
    by_abbrev = {league.abbrev.upper(): league for league in leagues}
    by_name = {league.name.casefold(): league for league in leagues}
    rows = [_PickerRow(entry) for entry in CATALOG]
    claimed = set()
    # Abbrev matches first, so an earlier entry's name match cannot steal one.
    for row in rows:
        league = by_abbrev.get(row.entry.abbrev)
        if league is not None:
            row.league = league
            claimed.add(league.pk)
    for row in rows:
        league = by_name.get(row.entry.name.casefold())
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


class LeagueSelectView(HostRequiredMixin, TemplateView):
    """Tick catalog leagues to create them; untick an unused one to delete it.

    Disabled rows (other apps, leagues in use, taken names) never change, so a
    tampered POST for them is ignored. Custom leagues are listed read-only.

    Disabled boxes are never posted, so the form also posts the pks of the
    leagues it showed (``shown``) and of those whose box was enabled
    (``removable``). Only a removable league missing from the ticks is
    deleted: one locked when the page loaded, or added since, is kept.
    """

    template_name = "league/select.html"

    def get_context_data(self, ticked=None, errors=(), **kwargs):
        rows, custom = _picker_rows(self.tournament, ticked)
        return super().get_context_data(
            rows=rows, custom_leagues=custom, errors=list(errors), **kwargs
        )

    def post(self, request, *args, **kwargs):
        ticked = set(request.POST.getlist("leagues"))
        shown = set(request.POST.getlist("shown"))
        removable = set(request.POST.getlist("removable"))
        try:
            with transaction.atomic():
                _lock(self.tournament)
                rows = [row for row in _picker_rows(self.tournament)[0] if row.entry.selectable]
                errors = [
                    f"Can't add {row.entry.name}: {row.blocked}"
                    for row in rows
                    if row.entry.abbrev in ticked and row.league is None and row.blocked
                ]
                if not errors:
                    removed, kept, unseen = self._delete_unticked(rows, ticked, shown, removable)
                    added = self._create_ticked(rows, ticked)
        except IntegrityError:
            errors = ["Another change to these leagues just happened. Check them and try again."]
        if errors:
            return self.render_to_response(self.get_context_data(ticked=ticked, errors=errors))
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
        return redirect("tournament:league_list", slug=self.tournament.slug)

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
        start = _max_order(self.tournament.leagues.all()) + 1
        for order, entry in enumerate(new, start=start):
            League.objects.create(
                tournament=self.tournament, name=entry.name, abbrev=entry.abbrev, order=order
            )
        return [entry.abbrev for entry in new]

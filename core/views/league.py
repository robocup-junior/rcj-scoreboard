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
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views import View
from django.views.generic import ListView, TemplateView
from django.views.generic.edit import CreateView, UpdateView

from core.archive import TournamentArchived, lock_tournament
from core.archive_views import TournamentLockedPostMixin
from core.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.forms.tournament import LeagueForm
from core.league_catalog import CATALOG, CatalogLeague, catalog_entry_by_name
from core.league_setup import create_catalog_leagues
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    archived_response,
)
from core.models import League, StageEntry, StageRound
from core.roles import Cap
from core.views.ordering import AppendOrderMixin, ReorderMixin
from rescue.league_provisioning import provision_rescue_league
from soccer import ranking, standings
from soccer.fixtures.single_elim import bracket_round_count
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


@dataclass
class _FixtureSummary:
    match_count: int
    #: Total rounds the stage runs: ``swiss_rounds`` for Swiss, bracket rounds for knockout.
    round_count: int | None
    # Counted like soccer.run_state's Progress header: byes excluded,
    # cancelled matches in neither bucket.
    reported_count: int = 0
    outstanding_count: int = 0
    # Swiss only: rounds generated so far, and non-bye matches generated / planned
    # across all ``swiss_rounds`` rounds (later rounds assume the latest round's size).
    current_round: int | None = None
    generated_match_count: int | None = None
    planned_match_count: int | None = None

    @property
    def rounds_left(self) -> int:
        """Swiss rounds still to generate; 0 for every other stage type."""
        if self.current_round is None or self.round_count is None:
            return 0
        # _swiss_fields never plans fewer rounds than were generated.
        return self.round_count - self.current_round

    @property
    def round_reported(self) -> bool:
        """Every generated match has a result (cancelled ones are closed out)."""
        return self.reported_count > 0 and self.outstanding_count == 0

    @property
    def round_plan_unknown(self) -> bool:
        """A Swiss stage whose round count is missing (its config row was deleted)."""
        return self.current_round is not None and self.round_count is None

    @property
    def is_complete(self) -> bool:
        """Every round is generated and reported; Swiss needs all ``swiss_rounds`` rounds."""
        return self.round_reported and not self.rounds_left and not self.round_plan_unknown

    @property
    def can_end_early(self) -> bool:
        """Swiss rounds remain, but nothing is scheduled and something was reported."""
        return bool(self.rounds_left) and self.round_reported

    @property
    def progress_total(self) -> int:
        """Denominator for "N/M done": the planned matches where known."""
        return self.planned_match_count or self.match_count


def _se_round_count(rows) -> int | None:
    """Bracket rounds; the third-place match shares the final's round."""
    # Split on the first colon only: labels such as "R16:3" contain another.
    labels = [row["code"].partition(":")[2] for row in rows if row["code"] and ":" in row["code"]]
    return bracket_round_count(labels) or None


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


def _swiss_fields(stage, played, round_ids, planned=()) -> dict:
    """Swiss summary fields from the stage's non-bye rows and ``[round_id, ...]`` by index.

    ``round_ids`` are the paired rounds, ``played`` their rows; ``planned`` are the
    pairing-pending rows of rounds planned ahead (#378).
    """
    current = len(round_ids)
    config = getattr(stage, "soccer_config", None)
    configured = (config.swiss_rounds if config else None) or None
    planned_rounds = max(current, configured or 0)
    latest = round_ids[-1] if round_ids else None
    per_round = sum(row["stage_round_id"] == latest for row in played)
    # Rounds with no rows yet (a stage that was not planned ahead) assume the latest size.
    rows_per_round = len(planned) + len(played)
    unplanned_rounds = max(
        planned_rounds - current - len({r["stage_round_id"] for r in planned}), 0
    )
    return {
        # Unknown (not "the generated rounds") when the config row is missing.
        "round_count": planned_rounds if configured else None,
        "current_round": current,
        "generated_match_count": len(played),
        "planned_match_count": rows_per_round + unplanned_rounds * per_round,
    }


def _summarise(stage, rows, round_ids, planned_round_ids=frozenset()) -> _FixtureSummary:
    planned = [row for row in rows if row["stage_round_id"] in planned_round_ids]
    rows = [row for row in rows if row["stage_round_id"] not in planned_round_ids]
    played = [row for row in rows if not row["is_bye"]]
    fields = {"round_count": None}
    if stage.stage_type == STAGE_TYPE_SWISS:
        fields = _swiss_fields(stage, played, round_ids, planned)
    elif stage.stage_type == STAGE_TYPE_SINGLE_ELIM:
        fields["round_count"] = _se_round_count(rows)
    elif stage.stage_type == STAGE_TYPE_ROUND_ROBIN:
        fields["round_count"] = _rr_round_count(rows)
    return _FixtureSummary(
        match_count=len(rows),
        reported_count=sum(row["status"] in Match.REPORTED_STATUSES for row in played),
        outstanding_count=sum(row["status"] == Match.Status.SCHEDULED for row in played),
        **fields,
    )


def _fixture_summaries(league, stages) -> dict[int, _FixtureSummary]:
    """``{stage_id: summary}`` for stages with matches, in two queries for the whole league."""
    rows_by_stage = defaultdict(list)
    for row in Match.objects.filter(stage__league=league).values(
        "stage_id",
        "stage_round_id",
        "code",
        "group",
        "home_team_id",
        "away_team_id",
        "status",
        "is_bye",
    ):
        rows_by_stage[row["stage_id"]].append(row)
    round_ids_by_stage = defaultdict(list)
    planned_ids_by_stage = defaultdict(set)
    for stage_id, round_id, paired_at in (
        StageRound.objects.filter(stage__league=league)
        .order_by("index")
        .values_list("stage_id", "id", "paired_at")
    ):
        if paired_at is None:
            planned_ids_by_stage[stage_id].add(round_id)
        else:
            round_ids_by_stage[stage_id].append(round_id)
    return {
        stage.id: _summarise(
            stage,
            rows_by_stage[stage.id],
            round_ids_by_stage[stage.id],
            planned_ids_by_stage[stage.id],
        )
        for stage in stages
        if rows_by_stage.get(stage.id)
    }


def next_stage_ready(summary) -> bool:
    """A source stage can seed a next stage once every planned round has results."""
    return summary is not None and summary.is_complete


@dataclass(frozen=True)
class NextStep:
    """The one primary action a stage offers next; ``kind`` names the step for templates."""

    kind: str
    label: str
    url: str
    #: "Fewer qualify than planned" and the like; the step stays available.
    hint: str = ""


def stage_next_step(stage, *, is_last: bool) -> NextStep | None:
    """What ``stage`` offers next on the league page, or ``None`` when nothing is due.

    Reads ``stage.fixture_summary`` and ``stage.advance_state`` as the league view sets them.
    In order: the next Swiss round once nothing in the current one is scheduled, then Advance
    into the following stage, then the final ranking of a finished last stage. Adding a stage
    after it stays a secondary action (setup, #378). Result entry is not covered yet (see #386).
    """
    if stage.league_app != "soccer":
        return None
    summary = stage.fixture_summary
    league = stage.league
    kwargs = {"slug": league.tournament.slug, "abbrev": league.abbrev, "pk": stage.pk}
    # Advance does not need fixtures in the source, so a stage without any keeps it.
    if summary is not None and summary.rounds_left:
        # Like the Swiss generator, a round with nothing scheduled is closed even when
        # every match in it was cancelled.
        if summary.outstanding_count:
            return None
        target = summary.current_round + 1
        return NextStep(
            kind="swiss_round",
            label=f"Generate round {target} of {summary.round_count}",
            url=reverse("tournament:stage_next_round_confirm", kwargs=kwargs),
        )
    state = stage.advance_state
    if state is not None and state.is_eligible:
        return NextStep(
            kind="advance",
            label=f"Advance to {stage.advance_target_name}",
            url=reverse("soccer:advance_preview", kwargs={**kwargs, "pk": stage.advance_target_pk}),
            hint=state.plan.note if state.plan is not None else "",
        )
    if is_last and summary is not None and summary.is_complete:
        # Whatever the type, the finished last stage's standings or ranking are the result.
        return NextStep(
            kind="final_ranking",
            label="Final ranking",
            url=reverse("soccer:stage_standings", kwargs=kwargs),
        )
    return None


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
    fields = tournament.fields.filter(Q(leagues__isnull=True) | Q(leagues=league))
    windows = FieldAvailability.objects.filter(field__in=fields.values("pk"))
    minutes_by_field = Counter()
    for field_id, starts_at, ends_at in windows.values_list("field_id", "starts_at", "ends_at"):
        minutes_by_field[field_id] += _window_minutes(starts_at, ends_at)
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
        summaries = _fixture_summaries(self.league, stages)
        can_schedule_edit = Cap.SCHEDULE_EDIT in self.staff.caps(self.league)
        for stage in stages:
            stage.fixture_summary = summaries.get(stage.id)
            stage.advance_state = None
            stage.next_step = None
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
            for stage in stages:
                stage.next_step = stage_next_step(stage, is_last=stage is stages[-1])
        # Only the last stage can end early into a new stage; earlier ones use Advance.
        if stages and stages[-1].fixture_summary is not None:
            stages[-1].can_end_early = stages[-1].fixture_summary.can_end_early
        # Only a finished last stage can take a new one after it, through "More".
        last = stages[-1] if stages else None
        if last is not None and last.league_app == "soccer" and last.fixture_summary is not None:
            last.can_add_after = last.fixture_summary.is_complete
        ctx["stages"] = stages
        ctx["materials_offer"] = self._materials_offer()
        # Suggested formats are soccer stage plans; Rescue provisions its own stages.
        if (
            Cap.LEAGUE_CONFIGURE in self.staff.caps(self.league)
            and not stages
            and self.league.league_type == League.Type.SOCCER
        ):
            ctx.update(self._format_suggestions_context())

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
        (league.team_count, "team"),
        (league.stage_count, "stage"),
        (league.field_count, "field"),
    ]
    parts = [f"{n} {noun}{pluralize(n)}" for n, noun in counts if n]
    return f"In use: {', '.join(parts)}." if parts else ""


def _with_usage(leagues):
    return leagues.annotate(
        team_count=Count("teams", distinct=True),
        stage_count=Count("stages", distinct=True),
        field_count=Count("fields", distinct=True),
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
    rows = [_PickerRow(entry) for entry in CATALOG]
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
    """Tick catalog leagues to create them; untick an unused one to delete it.

    Disabled rows (other apps, leagues in use, taken names) never change, so a
    tampered POST for them is ignored. Custom leagues are listed read-only.

    Disabled boxes are never posted, so the form also posts the pks of the
    leagues it showed (``shown``) and of those whose box was enabled
    (``removable``). Only a removable league missing from the ticks is
    deleted: one locked when the page loaded, or added since, is kept.
    """

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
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
                lock_tournament(self.tournament.pk)
                rows = [row for row in _picker_rows(self.tournament)[0] if row.entry.selectable]
                errors = [
                    f"Can't add {row.entry.name}: {row.blocked}"
                    for row in rows
                    if row.entry.abbrev in ticked and row.league is None and row.blocked
                ]
                if not errors:
                    removed, kept, unseen = self._delete_unticked(rows, ticked, shown, removable)
                    added = self._create_ticked(rows, ticked)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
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
        create_catalog_leagues(self.tournament, new)
        return [entry.abbrev for entry in new]

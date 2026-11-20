"""Public tournament-wide schedule, filterable by league / day / field and grouped by local day."""

import datetime as dt
from itertools import groupby

from django.db.models import Case, Prefetch, Value, When
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.models import tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap, Sport
from core.widgets import league_label
from soccer.models import Match, MatchReferee
from soccer.published import only_what_the_caller_may_see, published_view
from soccer.views.results_entry import parse_match_filters

# Who officiates first, then who is on standby: the choices' declaration order.
ROLE_RANK = Case(
    *(When(role=role, then=Value(rank)) for rank, role in enumerate(MatchReferee.Role.values))
)


def group_by_day(matches, tz):
    """``(local date or None, matches)`` runs of consecutive same-day matches.

    Expects start-ordered input with unscheduled matches last, so each day is one run.
    """

    def day(match):
        return match.scheduled_start.astimezone(tz).date() if match.scheduled_start else None

    return [(key, list(group)) for key, group in groupby(matches, key=day)]


def _sort_key(match):
    start = match.scheduled_start
    return (
        start is None,
        start or dt.datetime.min.replace(tzinfo=dt.UTC),
        match.field.name if match.field else "",
        match.stage.league.order,
        match.stage.order,
        match.sequence,
    )


class ScheduleView(PublicOrMemberMixin, TemplateView):
    template_name = "soccer/schedule.html"
    # The page's ``caps``: a match code links to its edit page for soccer result staff only.
    capability_sport = Sport.SOCCER

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        tz = tournament_tz(tournament)
        filters, _ = parse_match_filters(self.request.GET, tz)
        leagues = list(tournament.leagues.order_by("order", "name"))
        # Schedule editors see their leagues' working values, internal matches included (Q6);
        # everyone else sees published matches only, as published (soccer.published).
        editable = {lg.pk for lg in leagues if Cap.SCHEDULE_EDIT in self.staff.caps(lg)}
        matches = only_what_the_caller_may_see(
            Match.objects.filter(stage__league__tournament=tournament, is_bye=False),
            self.staff,
            leagues,
        )
        loaded = (
            matches.select_related("home_team", "away_team", "field", "stage__league")
            # Names only: the referee's notes, availability and conflicts stay private.
            .prefetch_related(
                Prefetch(
                    "match_referees",
                    queryset=MatchReferee.objects.select_related("referee__person").order_by(
                        ROLE_RANK, "referee__person__last_name", "referee__person__first_name"
                    ),
                )
            )
        )
        working = [m for m in loaded if m.stage.league_id in editable]
        rows = working + published_view(m for m in loaded if m.stage.league_id not in editable)
        for m in rows:
            m.shown_home = m.public_home_label
            m.shown_away = m.public_away_label
            m.is_internal = not m.is_published
        # Day and field come from what is shown (the snapshot for the public), so they are
        # filtered here rather than in the database: an unpublished move must not leak.
        if filters["leagues"]:
            rows = [m for m in rows if m.stage.league.abbrev in filters["leagues"]]
        if filters["date"] is not None:
            rows = [
                m
                for m in rows
                if m.scheduled_start and m.scheduled_start.astimezone(tz).date() == filters["date"]
            ]
        if filters["field_ids"]:
            rows = [m for m in rows if m.field_id in filters["field_ids"]]
        rows.sort(key=_sort_key)
        fields = sorted(tournament.fields.all(), key=natural_name_key)
        return super().get_context_data(
            day_groups=group_by_day(rows, tz),
            fields=fields,
            league_pick=[(lg.abbrev, league_label(lg)) for lg in leagues],
            field_pick=[(f.pk, f.name) for f in fields],
            display_tz=tz,
            filter_leagues=filters["leagues"],
            filter_field_ids=filters["field_ids"],
            filter_date=filters["date"],
            active_filters=bool(
                filters["leagues"] or filters["field_ids"] or filters["date"] is not None
            ),
            **kwargs,
        )

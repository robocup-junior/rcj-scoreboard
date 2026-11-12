"""Public tournament-wide schedule, filterable by league / day / field and grouped by local day."""

from itertools import groupby

from django.db.models import Case, F, Prefetch, Value, When
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.models import tournament_tz
from core.roles import Sport
from soccer.models import Match, MatchReferee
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


class ScheduleView(PublicOrMemberMixin, TemplateView):
    template_name = "soccer/schedule.html"
    # The page's ``caps``: a match code links to its edit page for soccer result staff only.
    capability_sport = Sport.SOCCER

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        tz = tournament_tz(tournament)
        filters, lookups = parse_match_filters(self.request.GET, tz)
        matches = Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
        rows = (
            matches.filter(**lookups)
            .select_related("home_team", "away_team", "field", "stage__league")
            # Names only: the referee's notes, availability and conflicts stay private.
            .prefetch_related(
                Prefetch(
                    "match_referees",
                    queryset=MatchReferee.objects.select_related("referee").order_by(
                        ROLE_RANK, "referee__last_name", "referee__first_name"
                    ),
                )
            )
            .order_by(
                F("scheduled_start").asc(nulls_last=True),
                "field__name",
                "stage__league__order",
                "stage__order",
                "sequence",
            )
        )
        days = matches.filter(scheduled_start__isnull=False).datetimes(
            "scheduled_start", "day", tzinfo=tz
        )
        return super().get_context_data(
            day_groups=group_by_day(rows, tz),
            leagues=tournament.leagues.order_by("order", "name"),
            fields=tournament.fields.order_by("name"),
            days=[day.date() for day in days],
            display_tz=tz,
            filter_league=filters["league"],
            filter_field=filters["field_id"],
            filter_date=filters["date"],
            active_filters=bool(lookups),
            **kwargs,
        )

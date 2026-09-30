"""Public tournament-wide schedule, filterable by league / day / venue and grouped by local day."""

from django.db.models import Case, F, Prefetch, Value, When
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from soccer.inspection import tournament_tz
from soccer.models import Match, MatchReferee
from soccer.views.progress import _group_by
from soccer.views.results_entry import parse_match_filters

# Who officiates first, then who is on standby: the choices' declaration order.
ROLE_RANK = Case(
    *(When(role=role, then=Value(rank)) for rank, role in enumerate(MatchReferee.Role.values))
)


def group_by_day(matches, tz):
    """``(local date or None, matches)`` in input order; start-ordered input keeps ``None`` last."""

    def day(match):
        return match.scheduled_start.astimezone(tz).date() if match.scheduled_start else None

    return list(_group_by(matches, day).items())


class ScheduleView(PublicOrMemberMixin, TemplateView):
    template_name = "soccer/schedule.html"

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        tz = tournament_tz(tournament)
        filters, lookups = parse_match_filters(self.request.GET, tz)
        matches = Match.objects.filter(stage__league__tournament=tournament, is_bye=False)
        rows = (
            matches.filter(**lookups)
            .select_related("home_team", "away_team", "venue", "stage__league")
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
                "venue__name",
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
            venues=tournament.venues.order_by("name"),
            days=[day.date() for day in days],
            display_tz=tz,
            filter_league=filters["league"],
            filter_venue=filters["venue_id"],
            filter_date=filters["date"],
            active_filters=bool(lookups),
            **kwargs,
        )

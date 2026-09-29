"""Public big-screen "next matches" display, tournament-wide or for one league."""

from django.db.models import F
from django.utils import timezone
from django.views.generic import TemplateView

from core.mixins import LeagueScopedMixin, PublicOrMemberMixin
from soccer.models import Match
from soccer.scheduling import effective_match_duration

PER_VENUE_LIMIT = 6
FLAT_LIMIT = 12
REFRESH_SECONDS = 30


def upcoming_matches(tournament, league=None):
    """Scheduled, dated, non-bye matches in time order; undated bracket rows are left out."""
    matches = Match.objects.filter(
        status=Match.Status.SCHEDULED, is_bye=False, scheduled_start__isnull=False
    )
    if league is not None:
        matches = matches.filter(stage__league=league)
    else:
        matches = matches.filter(stage__league__tournament=tournament)
    return matches.select_related(
        "home_team",
        "away_team",
        "venue",
        "stage__league__tournament__schedule_template",
    ).order_by(F("scheduled_start").asc(nulls_last=True), "stage__order", "sequence")


def partition_now_playing(matches, now):
    """Split into ``(now_playing, upcoming)``, keeping input order.

    There is no in-progress status, so a match counts as live from its start for its
    effective slot length; a match that outlives its slot without being reported is dropped.
    """
    now_playing, upcoming = [], []
    for match in matches:
        if match.scheduled_start > now:
            upcoming.append(match)
        elif now <= match.scheduled_start + effective_match_duration(match):
            now_playing.append(match)
    return now_playing, upcoming


def group_by_venue(matches, limit):
    """``(venue, rows)`` by venue name with the unassigned bucket last, each capped at ``limit``.

    The cap is per venue so a busy field cannot push the others off the screen.
    """
    buckets = {}
    for match in matches:
        _, rows = buckets.setdefault(match.venue_id, (match.venue, []))
        if len(rows) < limit:
            rows.append(match)
    return sorted(buckets.values(), key=lambda b: (b[0] is None, b[0].name if b[0] else ""))


class NextMatchesView(PublicOrMemberMixin, TemplateView):
    template_name = "soccer/display.html"

    def display_league(self):
        return None

    def get_context_data(self, **kwargs):
        league = self.display_league()
        now = timezone.now()
        now_playing, upcoming = partition_now_playing(
            upcoming_matches(self.tournament, league), now
        )
        multi_venue = len({m.venue_id for m in upcoming}) > 1
        return super().get_context_data(
            league=league,
            now_playing=now_playing,
            venue_groups=group_by_venue(upcoming, PER_VENUE_LIMIT if multi_venue else FLAT_LIMIT),
            multi_venue=multi_venue,
            refresh_seconds=REFRESH_SECONDS,
            generated_at=now,
            **kwargs,
        )


class LeagueNextMatchesView(LeagueScopedMixin, NextMatchesView):
    def display_league(self):
        return self.league

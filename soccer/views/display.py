"""Public big-screen "next matches" display, tournament-wide or for one league, and the livestream
overlay of a field."""

from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.generic import TemplateView

from core.i18n import choice
from core.mixins import LeagueScopedMixin, PublicOrMemberMixin
from core.models import Field
from soccer.models import Match
from soccer.publish.snapshot import published_view
from soccer.schedule.timing import effective_match_duration
from soccer.services.live_push import playing_now

PER_FIELD_LIMIT = 6
FLAT_LIMIT = 12
REFRESH_SECONDS = 30


def upcoming_matches(tournament, league=None):
    """Published, scheduled, dated, non-bye matches in time order; undated bracket rows are
    left out. The page is public, so internal matches never appear, and the times, tables and
    teams are those of the published snapshot (not the working values). A list."""
    # Not filtered on the working status: a match cancelled but not yet published still reads
    # as scheduled in the published version, and filtering waits for that view (P-4).
    matches = (
        Match.objects.published().filter(is_bye=False).exclude(status__in=Match.REPORTED_STATUSES)
    )
    if league is not None:
        matches = matches.filter(stage__league=league)
    else:
        matches = matches.filter(stage__league__tournament=tournament)
    rows = published_view(
        matches.select_related(
            "home_team",
            "away_team",
            "field",
            "stage__league__tournament__schedule_template",
            "stage__league__schedule_overrides",
        )
    )
    rows = [m for m in rows if m.scheduled_start is not None and m.status == Match.Status.SCHEDULED]
    return sorted(rows, key=lambda m: (m.scheduled_start, m.stage.order, m.sequence))


def partition_now_playing(matches, now, playing):
    """Split into ``(now_playing, upcoming)``, keeping input order.

    ``playing``: the matches the referees' phones say are being played, to their fields; also
    those of other leagues. Any other match counts as being played from its start for its
    effective slot length, unless one of ``playing`` still holds its field; a match that outlives its slot without being reported is dropped.
    """
    held = set(playing.values()) - {None}
    now_playing, upcoming = [], []
    for match in matches:
        if match.pk in playing:
            now_playing.append(match)
        elif match.scheduled_start > now:
            upcoming.append(match)
        elif now <= match.scheduled_start + effective_match_duration(match):
            (upcoming if match.field_id in held else now_playing).append(match)
    return now_playing, upcoming


def group_by_field(matches, limit):
    """``(field, rows)`` by field name with the unassigned bucket last, each capped at ``limit``.

    The cap is per field so a busy field cannot push the others off the screen.
    """
    buckets = {}
    for match in matches:
        _, rows = buckets.setdefault(match.field_id, (match.field, []))
        if len(rows) < limit:
            rows.append(match)
    return sorted(buckets.values(), key=lambda b: (b[0] is None, b[0].name if b[0] else ""))


class NextMatchesView(PublicOrMemberMixin, TemplateView):
    template_name = "soccer/display.html"

    def display_league(self):
        return None

    def get_context_data(self, **kwargs):
        choice.fix(self.request, self.request.GET.get("lang"))  # the link a TV opens
        league = self.display_league()
        now = timezone.now()
        now_playing, upcoming = partition_now_playing(
            upcoming_matches(self.tournament, league), now, playing_now(self.tournament)
        )
        multi_field = len({m.field_id for m in upcoming}) > 1
        return super().get_context_data(
            league=league,
            now_playing=now_playing,
            field_groups=group_by_field(upcoming, PER_FIELD_LIMIT if multi_field else FLAT_LIMIT),
            multi_field=multi_field,
            refresh_seconds=REFRESH_SECONDS,
            generated_at=now,
            **kwargs,
        )


class LeagueNextMatchesView(LeagueScopedMixin, NextMatchesView):
    def display_league(self):
        return self.league


class FieldOverlayView(PublicOrMemberMixin, TemplateView):
    """The match being played on a field, by the field display's rules, on a transparent page
    for the livestream (an OBS browser source); empty while there is none."""

    template_name = "soccer/overlay.html"

    def get_context_data(self, **kwargs):
        fields = self.tournament.fields.filter(group=Field.Group.SOCCER)
        field = get_object_or_404(fields, pk=self.kwargs["pk"])
        playing = playing_now(self.tournament)
        now_playing, _ = partition_now_playing(
            upcoming_matches(self.tournament), timezone.now(), playing
        )
        here = [match for match in now_playing if match.field_id == field.pk]
        match = max(here, key=lambda m: (m.pk in playing, m.scheduled_start), default=None)
        return super().get_context_data(field=field, match=match, **kwargs)

"""The livestream overlay of a soccer field (an OBS browser source), and the page that explains how
it gets into OBS."""

from __future__ import annotations

import datetime
from urllib.parse import quote

from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.mixins import PublicOrMemberMixin
from core.models import Field, Tournament, tournament_tz
from core.numbering import natural_name_key
from core.roles import Cap
from soccer.models import Match
from soccer.publish.snapshot import published_view
from soccer.results.scoring import result_text
from soccer.services import overlay_key
from soccer.services.live_push import playing_now
from soccer.views.display import partition_now_playing, upcoming_matches

#: After a match its result stands in front for this long, then the next match does.
RESULT_FIRST = datetime.timedelta(minutes=3)


class OverlayKeyMixin(PublicOrMemberMixin):
    """``?key=`` (``soccer.services.overlay_key``) opens the page like a public one."""

    @cached_property
    def key(self) -> str:
        return ""

    def ensure_visible(self, request) -> None:
        if key := request.GET.get("key", ""):
            tournament = Tournament.objects.filter(slug=self.kwargs.get("slug")).first()
            if tournament is not None and overlay_key.opens(key, tournament):
                self.tournament, self.key = tournament, key
                return
        super().ensure_visible(request)


def last_and_next(tournament, field, upcoming, now) -> list[Match]:
    """Between two matches: the last one of today with its result and the next one of today, the
    more important one first."""
    tz = tournament_tz(tournament)
    today = now.astimezone(tz).date()

    def is_here_today(match):
        start = match.scheduled_start
        return match.field_id == field.pk and start and start.astimezone(tz).date() == today

    midnight = datetime.datetime.combine(today, datetime.time(), tzinfo=tz)
    reported = Match.objects.published().filter(
        stage__league__tournament=tournament,
        is_bye=False,
        status__in=Match.REPORTED_STATUSES,
        reported_at__gte=midnight,
    )
    over = [
        match
        for match in published_view(
            reported.select_related("home_team", "away_team", "field", "stage__league")
        )
        if match.status in Match.REPORTED_STATUSES and is_here_today(match)
    ]
    last = max(over, key=lambda match: match.scheduled_start, default=None)
    coming = next((m for m in upcoming if is_here_today(m) and m.scheduled_start > now), None)
    if last:
        cap = last.stage.league.goal_diff_cap
        last.result = result_text(last, cap) or last.get_status_display()
    pair = [coming, last]
    if last and now < last.reported_at + RESULT_FIRST:
        pair.reverse()
    return [match for match in pair if match]


class FieldOverlayView(OverlayKeyMixin, TemplateView):
    """The match being played on a field, by the field display's rules, on a transparent page.
    Between two matches: the last result and the next match."""

    template_name = "soccer/overlay.html"

    def get_context_data(self, **kwargs):
        fields = self.tournament.fields.filter(group=Field.Group.SOCCER)
        field = get_object_or_404(fields, pk=self.kwargs["pk"])
        now = timezone.now()
        now_playing, upcoming = partition_now_playing(
            upcoming_matches(self.tournament), now, playing_now(self.tournament)
        )
        here = [match for match in now_playing if match.field_id == field.pk]
        match = max(here, key=lambda m: m.scheduled_start, default=None)
        return super().get_context_data(
            field=field,
            match=match,
            between=[] if match else last_and_next(self.tournament, field, upcoming, now),
            tz=tournament_tz(self.tournament),
            key=self.key,
            **kwargs,
        )


class OverlaysView(OverlayKeyMixin, TemplateView):
    """The soccer fields as links to drag into OBS or to copy, with a guide. Whoever manages the
    displays gets links with the key, and so does a volunteer who came with it."""

    template_name = "soccer/overlays.html"

    def get_context_data(self, **kwargs):
        organizer = Cap.SCREENS_MANAGE in self.staff.caps()
        key = self.key or (overlay_key.key_for(self.tournament) if organizer else "")
        fields = sorted(
            self.tournament.fields.filter(group=Field.Group.SOCCER), key=natural_name_key
        )
        for field in fields:
            field.link = overlay_key.link_to(self, "soccer:field_overlay", key, pk=field.pk)
            # OBS takes the name of the source from the link, and the size from its own picture.
            name = quote(f"Score {field.name}")  # %20: OBS keeps a plus sign
            field.drag_link = f"{field.link}{'&' if key else '?'}layer-name={name}"
        return super().get_context_data(
            fields=fields,
            has_key=bool(key),
            volunteer_link=overlay_key.link_to(self, "soccer:overlays", key) if organizer else "",
            formats=FORMATS,
            **kwargs,
        )


def _format(name, short, width, height) -> dict:
    """The numbers of the drawing. The plate's edges are those of overlay.css, in parts of the
    picture's width, for two team names of usual length."""
    share = width / 1920
    return {
        "name": name,
        "short": short,
        "width": width,
        "height": height,
        "top": round(850 * share),
        "plate_height": round(130 * share),
        "free": round(280 * share),  # two plates between matches start at 808 px
        "widest": round(1728 * share),
    }


FORMATS = [_format("Full HD", "FHD", 1920, 1080), _format("Ultra HD, 4K", "UHD", 3840, 2160)]

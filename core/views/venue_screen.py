"""A public TV screen for a tournament or league. No staff data even on a host's laptop."""

from django.http import Http404
from django.shortcuts import get_object_or_404
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from core.calendar.public import public_items
from core.calendar.screen import slides
from core.mixins import PublicOrMemberMixin
from core.models import ShortLink, tournament_tz
from core.views.join import qr_svg

REFRESH_SECONDS = 20


def _share(request, title, path):
    """Use an existing site-admin short link when available. Viewing never creates one."""
    url = request.build_absolute_uri(path)
    code = (
        ShortLink.objects.filter(target_url=url)
        .order_by("pk")
        .values_list("code", flat=True)
        .first()
    )
    if code:
        url = request.build_absolute_uri(reverse("core:shortlink_redirect", args=[code]))
    return {
        "title": title,
        "path": path,
        "url": url,
        "qr": qr_svg(url, title=f"QR code for {title.lower()}"),
    }


def share_links(request, tournament):
    return [
        _share(request, title, reverse(name, kwargs={"slug": tournament.slug}))
        for title, name in (
            ("Public page", "tournament:dashboard"),
            ("Venue screen", "tournament:venue_screen"),
        )
    ]


class VenueScreenView(PublicOrMemberMixin, TemplateView):
    template_name = "calendar/screen.html"

    def ensure_visible(self, request):
        super().ensure_visible(request)
        # A TV may still be signed in as the host when the tournament goes private.
        if not self.tournament.is_public:
            raise Http404

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        query = {}
        league = None
        landing = self.url("tournament:dashboard")
        if abbrev := self.request.GET.get("league"):
            league = get_object_or_404(tournament.leagues, abbrev=abbrev.upper())
            query["league"] = league.abbrev
            landing = self.url("tournament:league_detail", abbrev=league.abbrev)
        panel = self.request.GET.get("panel", "")
        if panel:
            if panel not in ("schedule", "interviews"):
                raise Http404
            query["panel"] = panel
        now = timezone.localtime(timezone.now(), tournament_tz(tournament))
        pages = slides(public_items(tournament, league=league), now, panel)
        try:
            index = int(self.request.GET.get("slide", "1")) - 1
        except ValueError:
            raise Http404 from None
        if not 0 <= index < len(pages):
            index = 0
        if index + 1 < len(pages):
            query["slide"] = index + 2
        return super().get_context_data(
            now=now,
            league=league,
            panel=panel,
            current=pages[index] if pages else None,
            number=index + 1,
            total=len(pages),
            refresh_seconds=REFRESH_SECONDS,
            next_url=reverse("tournament:venue_screen", kwargs=self.url_kwargs(), query=query),
            landing=_share(self.request, "Public schedule", landing),
            **kwargs,
        )

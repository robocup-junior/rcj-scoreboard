"""A public TV screen for a tournament or league. No staff data even on a host's laptop.

The address holds everything a TV needs, so it reopens with no clicks: ``?leagues=SIR,SV``
(the chooser sends ``leagues=SIR&leagues=SV``) and ``mode=rotate`` (one league per page, in
turn) or ``mode=combined`` (one list, each row naming its league). ``?league=SIR`` alone is one
league. A link with ``mode`` or ``leagues`` but no league is refused, never widened to all.
"""

from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView

from core.calendar.public import public_items
from core.calendar.screen import slides
from core.mixins import PublicOrMemberMixin
from core.models import ShortLink, tournament_tz
from core.views.join import qr_svg

REFRESH_SECONDS = 20
ROTATE, COMBINED = "rotate", "combined"
# The chooser's Show list (calendar/_screen_chooser.html), the default first.
MODES = ((ROTATE, f"Rotate, {REFRESH_SECONDS} s each"), (COMBINED, "One combined list"))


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

    def chosen_leagues(self):
        """The leagues the address names, in the tournament's order; None: the whole tournament.
        An empty choice is ``[]`` (refused), an unknown league a 404."""
        query = self.request.GET
        codes = {
            code.strip().upper()
            for value in query.getlist("leagues")
            for code in value.split(",")
            if code.strip()
        }
        if alias := query.get("league"):
            codes.add(alias.upper())
        if not codes:
            return [] if "mode" in query or "leagues" in query else None
        chosen = [
            league
            for league in self.tournament.leagues.order_by("order", "name")
            if league.abbrev in codes
        ]
        if len(chosen) != len(codes):
            raise Http404
        return chosen

    def render_to_response(self, context, **kwargs):
        if context.get("refused"):
            kwargs["status"] = 400
        return super().render_to_response(context, **kwargs)

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        params = self.request.GET
        mode = params.get("mode") or ROTATE
        if mode not in dict(MODES):
            raise Http404
        chosen = self.chosen_leagues()
        if chosen == []:
            # A TV shows nothing rather than every league.
            return super().get_context_data(refused=True, **kwargs)
        query = {}
        league = chosen[0] if chosen and len(chosen) == 1 else None
        landing = self.url("tournament:dashboard")
        if league:
            landing = self.url("tournament:league_detail", abbrev=league.abbrev)
        if "leagues" in params or "mode" in params:
            query["leagues"] = ",".join(lg.abbrev for lg in chosen)
            query["mode"] = mode
        elif league:
            query["league"] = league.abbrev
        panel = params.get("panel", "")
        if panel:
            if panel not in ("schedule", "interviews"):
                raise Http404
            query["panel"] = panel
        now = timezone.localtime(timezone.now(), tournament_tz(tournament))
        pages = slides(
            public_items(tournament, leagues=chosen),
            now,
            panel,
            leagues=chosen or (),
            rotate=mode == ROTATE,
        )
        try:
            index = int(params.get("slide", "1")) - 1
        except ValueError:
            raise Http404 from None
        if not 0 <= index < len(pages):
            index = 0
        if index + 1 < len(pages):
            query["slide"] = index + 2
        return super().get_context_data(
            now=now,
            league=league,
            leagues=chosen if chosen and len(chosen) > 1 else [],
            mode=mode,
            panel=panel,
            current=pages[index] if pages else None,
            number=index + 1,
            total=len(pages),
            dots=range(1, len(pages) + 1),
            refresh_seconds=REFRESH_SECONDS,
            next_url=reverse("tournament:venue_screen", kwargs=self.url_kwargs(), query=query),
            landing=_share(self.request, "Public schedule", landing),
            **kwargs,
        )

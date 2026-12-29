"""A public TV screen for a tournament or league. No staff data even on a host's laptop.

The address holds everything a TV needs, so it reopens with no clicks: what it shows
(``Setting.from_query``: ``?leagues=SIR,SV&mode=combined&show=next,results…``) and its shape
(``?size=27&orient=portrait``). A link with ``mode`` or ``leagues`` but no league is refused,
never widened to all; a link with none of them shows every league. A room link (``?room=…``)
stays on the interviews in that room across all leagues. ``&lang=de`` fixes the language of
either, whatever the browser of the TV asks for.
"""

from dataclasses import replace

from django.http import Http404
from django.urls import reverse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.generic import TemplateView

from core.calendar.screen import interview_door, pages
from core.calendar.screen_setting import PANELS, Setting, Shape
from core.i18n import choice
from core.mixins import PublicOrMemberMixin
from core.models import Field, ShortLink, tournament_tz
from core.roles import Cap
from core.views.join import qr_svg


def _share(request, path, qr_title):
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
        "path": path,
        "url": url,
        "qr": qr_svg(url, title=qr_title),
    }


def share_links(request, tournament):
    return [
        {
            "title": title,
            **_share(
                request,
                reverse(name, kwargs={"slug": tournament.slug}),
                qr_title,
            ),
        }
        for title, qr_title, name in (
            (_("Public page"), _("QR code for the public page"), "tournament:dashboard"),
            (_("Venue screen"), _("QR code for the venue screen"), "tournament:venue_screen"),
        )
    ]


def screen_context(request, tournament, shape, page_list, index, *, refresh_seconds, next_url):
    """What ``calendar/screen.html`` needs to show page ``index`` of ``page_list`` in ``shape``.
    ``next_url`` None: no refresh (a still preview). The panel links keep ``preview=1``.

    ``page_bar`` fills along the bottom edge until the next page: over the page's seconds, from
    the seconds already gone (``refresh_seconds`` is what is left of it). None when no other
    page follows."""
    page = page_list[index]
    setting = page.setting
    single = setting.leagues[0] if len(setting.leagues) == 1 else None
    extra = {**shape.query(), **({"preview": "1"} if request.GET.get("preview") == "1" else {})}

    def link(shown):
        return reverse(
            "tournament:venue_screen",
            kwargs={"slug": tournament.slug},
            query={**shown.query(), **extra},
        )

    every = replace(setting, panels=tuple(key for key, _label in PANELS))
    panel_links = [
        {"label": _("All"), "url": link(every), "current": setting.panels == every.panels}
    ]
    panel_links += [
        {"label": label, "url": link(setting.only(key)), "current": setting.panels == (key,)}
        for key, label in PANELS
    ]
    landing = None
    if setting.qr:
        path = (
            reverse("tournament:league_detail", args=[tournament.slug, single.abbrev])
            if single
            else reverse("tournament:dashboard", args=[tournament.slug])
        )
        landing = _share(request, path, _("QR code for the public schedule"))
    return {
        "tournament": tournament,
        "setting": setting,
        "shape": shape,
        "league": page.league or single,
        "leagues": setting.leagues if len(setting.leagues) > 1 and not page.league else (),
        "sections": page.sections,
        "number": index + 1,
        "total": len(page_list),
        "dots": range(1, len(page_list) + 1),
        "now": timezone.localtime(timezone.now(), tournament_tz(tournament)),
        "refresh_seconds": refresh_seconds,
        "next_url": next_url,
        "page_bar": (
            {"seconds": setting.seconds, "elapsed": setting.seconds - refresh_seconds}
            if next_url and len(page_list) > 1
            else None
        ),
        "landing": landing,
        "panel_links": panel_links,
    }


class ScreenVisibleMixin(PublicOrMemberMixin):
    """A screen shows public data only, and only while the tournament is public; ``preview=1``
    shows a private tournament's screen to someone who may manage screens."""

    @cached_property
    def previewing(self) -> bool:
        """``preview=1`` from someone who may manage screens: shown while the tournament is
        private too. Still public data only."""
        return self.request.GET.get("preview") == "1" and Cap.SCREENS_MANAGE in self.staff.caps()

    def ensure_visible(self, request):
        super().ensure_visible(request)
        # A TV may still be signed in as the host when the tournament goes private.
        if not self.tournament.is_public and not self.previewing:
            raise Http404


# The configurator previews the screen in a frame on the same site.
@method_decorator(xframe_options_sameorigin, name="dispatch")
class VenueScreenView(ScreenVisibleMixin, TemplateView):
    template_name = "calendar/screen.html"

    def render_to_response(self, context, **kwargs):
        if context.get("refused"):
            kwargs["status"] = 400
        return super().render_to_response(context, **kwargs)

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        params = self.request.GET
        choice.fix(self.request, params.get("lang"))
        if "room" in params:
            rooms = tournament.fields.filter(group=Field.Group.ROOM)
            room = next((r for r in rooms if str(r.pk) == params["room"]), None)
            if room is None:
                raise Http404
            now = timezone.localtime(timezone.now(), tournament_tz(tournament))
            return super().get_context_data(
                door=interview_door(tournament, room, now),
                now=now,
                refresh_seconds=Setting.seconds,
                next_url=self.request.get_full_path(),
                **kwargs,
            )
        setting = Setting.from_query(params, list(tournament.leagues.order_by("order", "name")))
        if setting.unknown:
            raise Http404
        if not setting.leagues and {"leagues", "league", "mode"} & set(params):
            # A TV shows nothing rather than every league.
            return super().get_context_data(refused=True, **kwargs)
        shape = Shape.from_query(params)
        page_list = pages(tournament, setting, shape)
        try:
            index = int(params.get("slide", "1")) - 1
        except ValueError:
            raise Http404 from None
        if not 0 <= index < len(page_list):
            index = 0
        query = {**setting.query(), **shape.query()}
        if self.previewing:
            query["preview"] = "1"
        if index + 1 < len(page_list):
            query["slide"] = index + 2
        context = screen_context(
            self.request,
            tournament,
            shape,
            page_list,
            index,
            refresh_seconds=page_list[index].setting.seconds,
            next_url=reverse("tournament:venue_screen", kwargs=self.url_kwargs(), query=query),
        )
        return super().get_context_data(**context, **kwargs)

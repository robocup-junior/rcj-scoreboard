"""The topbar trail after "Home / <tournament>", built the way the sidebar is laid out.

Sport pages read ``<Sport> / <tool> / <league> / <stage>`` (each part only when the page
sits in it); other tournament pages read ``<section>``. Templates append only what lies
below that (``{% block topbar_crumbs_extra %}``), so no page repeats a crumb.
"""

from dataclasses import dataclass
from urllib.parse import urlsplit

from django.urls import reverse

from core.models import League
from core.sports import SPORTS_BY_KEY, page_sport, stage_url
from documents.nav import DOCUMENTS_TAB_VIEWS
from inspection.nav import INSPECTION_TAB_VIEWS
from interviews.nav import INTERVIEW_TAB_VIEWS


@dataclass(frozen=True)
class Crumb:
    label: str
    url: str | None  # None: the current page


def find_league(match, leagues=None):
    """The URL's league: from ``leagues`` when the sidebar already loaded them, else queried."""
    abbrev = match.kwargs.get("abbrev")
    if not abbrev:
        return None
    if leagues is not None:
        return next((lg for lg in leagues if lg.abbrev.lower() == abbrev.lower()), None)
    return League.objects.filter(
        tournament__slug=match.kwargs.get("slug"), abbrev__iexact=abbrev
    ).first()


def _stage_crumb(slug, league, pk) -> Crumb | None:
    """The league's stage ``pk``; its link is the one the sidebar gave it (``nav_url``), or
    the public one for a league the sidebar did not load."""
    stages = getattr(league, "nav_stages", None)
    stage = (
        next((st for st in stages if st.pk == pk), None)
        if stages is not None
        else league.stages.filter(pk=pk).first()
    )
    if stage is None:
        return None
    return Crumb(stage.name, getattr(stage, "nav_url", None) or stage_url(slug, league, stage, ()))


_TAB_VIEWS = DOCUMENTS_TAB_VIEWS | INSPECTION_TAB_VIEWS | INTERVIEW_TAB_VIEWS


def is_tab_view(view_name: str) -> bool:
    """Whether the page is one tab of the Documents, Inspection or Interviews page (not a page
    below it)."""
    return view_name in _TAB_VIEWS


def trail(match, section, path, league) -> list[Crumb]:
    slug = match.kwargs.get("slug")
    view_name = getattr(match, "view_name", None) or ""
    sport = SPORTS_BY_KEY.get(page_sport(league, section.key if section else None))
    crumbs = []
    tool = None
    if sport is not None and sport.landing:
        crumbs.append(Crumb(sport.label, sport.url(slug)))
        tool = next((t for t in sport.tools if t.owns(view_name, sport.key, sport.key)), None)
        if tool is not None:
            crumbs.append(Crumb(tool.label, tool.url(slug)))
    elif section is not None:
        url = reverse(section.landing, kwargs={"slug": slug}) if section.landing else None
        crumbs.append(Crumb(section.label, url))
    # A shared tool's pages (Documents) are not in a league: the tool is the sidebar item,
    # whatever league they open.
    if league is not None and not (tool and tool.query):
        kwargs = {"slug": slug, "abbrev": league.abbrev}
        crumbs.append(Crumb(league.abbrev, reverse("tournament:league_detail", kwargs=kwargs)))
        in_stage = "stages/<int:pk>" in (getattr(match, "route", None) or "")
        if in_stage and (stage := _stage_crumb(slug, league, match.kwargs.get("pk"))):
            crumbs.append(stage)
    # The page itself is the last crumb: shown, not linked.
    on_tool_page = tool is not None and tool.tab_pages and league is None
    if crumbs and (
        is_tab_view(view_name) or on_tool_page or urlsplit(crumbs[-1].url or "").path == path
    ):
        crumbs[-1] = Crumb(crumbs[-1].label, None)
    return crumbs

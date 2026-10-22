"""The topbar trail after "Home / <tournament>", built the way the sidebar is laid out.

Sport pages read ``<Sport> / <tool> / <league> / <stage>`` (each part only when the page
sits in it); other tournament pages read ``<section>``. Templates append only what lies
below that (``{% block topbar_crumbs_extra %}``), so no page repeats a crumb.
"""

from dataclasses import dataclass

from django.urls import reverse

from core.models import League
from core.sports import SPORTS, SPORTS_BY_KEY, stage_url

# Section keys (core.nav_sections) that belong to a sport even without a league in the URL.
_SECTION_SPORT = {key: sport.key for sport in SPORTS for key in sport.sections} | {
    "inspection": League.Type.SOCCER
}


@dataclass(frozen=True)
class Crumb:
    label: str
    url: str | None  # None: the current page


def page_sport(match, section, leagues=None) -> str | None:
    """The sport the page belongs to, from its league (if any) or its section."""
    league = find_league(match, leagues)
    if league is not None:
        return league.league_type
    return _SECTION_SPORT.get(section.key) if section is not None else None


def find_league(match, leagues=None):
    """The URL's league: from ``leagues`` when the sidebar already loaded them, else queried."""
    abbrev = match.kwargs.get("abbrev")
    if not abbrev:
        return None
    if leagues is not None:
        return next((lg for lg in leagues if lg.abbrev.lower() == abbrev.lower()), None)
    if not hasattr(match, "_crumb_league"):
        match._crumb_league = League.objects.filter(
            tournament__slug=match.kwargs.get("slug"), abbrev__iexact=abbrev
        ).first()
    return match._crumb_league


def trail(
    match, section, path, league_caps=lambda league: frozenset(), leagues=None
) -> list[Crumb]:
    slug = match.kwargs.get("slug")
    view_name = getattr(match, "view_name", None) or ""
    league = find_league(match, leagues)
    sport = SPORTS_BY_KEY.get(page_sport(match, section, leagues))
    crumbs = []
    if sport is not None and sport.landing:
        crumbs.append(Crumb(sport.label, reverse(sport.landing, kwargs={"slug": slug})))
        tool = next((t for t in sport.tools if view_name.startswith(t.prefixes)), None)
        if tool is not None:
            crumbs.append(Crumb(tool.label, reverse(tool.url_name, kwargs={"slug": slug})))
    elif section is not None:
        url = reverse(section.landing, kwargs={"slug": slug}) if section.landing else None
        crumbs.append(Crumb(section.label, url))
    if league is not None:
        kwargs = {"slug": slug, "abbrev": league.abbrev}
        crumbs.append(Crumb(league.abbrev, reverse("tournament:league_detail", kwargs=kwargs)))
        if "stages/<int:pk>" in (getattr(match, "route", None) or ""):
            pk = match.kwargs.get("pk")
            stages = getattr(league, "nav_stages", None)
            stage = (
                next((st for st in stages if st.pk == pk), None)
                if stages is not None
                else league.stages.filter(pk=pk).first()
            )
            if stage is not None:
                url = stage_url(slug, league, stage, league_caps(league))
                crumbs.append(Crumb(stage.name, url))
    # The page itself is the last crumb: shown, not linked.
    if crumbs and crumbs[-1].url == path:
        crumbs[-1] = Crumb(crumbs[-1].label, None)
    return crumbs

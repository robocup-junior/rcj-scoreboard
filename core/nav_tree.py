"""The sidebar's Leagues tree: one group per sport, its shared tools, then its leagues.

Built by ``core.context_processors.nav`` from rows it has already fetched, so it runs no
queries. Each group links to the sport's overview page, lists the tools every league of
that sport shares (the ones the caller may open), then the sport's leagues and their
stages. A sport only gets a group once the tournament has a league of it.
"""

from dataclasses import dataclass

from django.urls import reverse

from core.models import League
from core.roles import Cap

HOSTS = "hosts"  # a tool only hosts open: the volunteer pages hold personal data


@dataclass(frozen=True)
class _Tool:
    label: str
    url_name: str
    # View-name prefixes of the pages that sit under the tool (highlights it).
    prefixes: tuple[str, ...]
    # Who sees it: a Cap held in the sport, HOSTS, or None for everyone who sees the sport.
    needs: Cap | str | None


_TOOLS = {
    League.Type.RESCUE: (
        _Tool("Rounds", "rescue:rounds", ("rescue:round",), Cap.LEAGUE_CONFIGURE),
        _Tool("Fields", "rescue:fields", ("rescue:field",), Cap.LEAGUE_CONFIGURE),
        _Tool(
            "Documents", "rescue:document_admin", ("rescue:document_",), Cap.RESCUE_DOCS_CONFIGURE
        ),
        _Tool("Cabinet", "rescue:cabinet_browse", ("rescue:cabinet_",), Cap.RESCUE_TEAM_SERVICES),
        _Tool(
            "Reservations",
            "rescue:reservation_list",
            ("rescue:reservation_",),
            Cap.RESCUE_TEAM_SERVICES,
        ),
        _Tool("Surveys", "rescue:survey_list", ("rescue:survey_",), Cap.RESCUE_TEAM_SERVICES),
        _Tool("Volunteers", "rescue:volunteers", ("rescue:volunteers",), HOSTS),
    ),
    League.Type.SOCCER: (
        _Tool("Referees", "tournament:referee_list", ("tournament:referee_",), None),
        _Tool("Volunteers", "soccer:volunteers", ("soccer:volunteers",), HOSTS),
    ),
}

# (sport, icon, overview URL name, core.nav_sections keys filed under the sport)
_SPORTS = (
    (League.Type.RESCUE, "△", "rescue:landing", frozenset({"rescue"})),
    (League.Type.SOCCER, "○", "soccer:landing", frozenset({"soccer", "referees"})),
    (League.Type.ONSTAGE, "◇", None, frozenset()),
)


@dataclass(frozen=True)
class NavLink:
    label: str
    url: str
    active: bool


@dataclass(frozen=True)
class NavSport:
    key: str
    label: str
    icon: str
    url: str | None  # the sport's overview page; OnStage has none
    active: bool  # the current page is the overview itself
    current: bool  # the current page sits anywhere in this group
    tools: list[NavLink]
    leagues: list


def sport_tree(leagues, *, slug, view_name, section_key, abbrev, caps_for, is_host):
    """The sport groups for ``leagues`` (already ordered), in a fixed sport order.

    ``caps_for(sport)`` gives the caller's caps in that sport; each league also gets
    ``nav_current``: the current page belongs to it (its ``abbrev`` is in the URL).
    """
    view_name = view_name or ""
    groups = []
    for sport, icon, landing, sections in _SPORTS:
        members = [league for league in leagues if league.league_type == sport]
        if not members:
            continue
        for league in members:
            league.nav_current = abbrev is not None and league.abbrev == abbrev
        caps = caps_for(sport) if sport in _TOOLS else frozenset()
        tools = [
            NavLink(
                tool.label,
                reverse(tool.url_name, kwargs={"slug": slug}),
                view_name.startswith(tool.prefixes),
            )
            for tool in _TOOLS.get(sport, ())
            if tool.needs is None or (is_host if tool.needs == HOSTS else tool.needs in caps)
        ]
        active = landing is not None and view_name == landing
        groups.append(
            NavSport(
                key=sport,
                label=League.Type(sport).label,
                icon=icon,
                url=reverse(landing, kwargs={"slug": slug}) if landing else None,
                active=active,
                current=active
                or section_key in sections
                or any(tool.active for tool in tools)
                or any(league.nav_current for league in members),
                tools=tools,
                leagues=members,
            )
        )
    return groups

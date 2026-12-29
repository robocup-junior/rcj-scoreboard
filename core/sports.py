"""One table of the sports: their overview page and the tools every league of a sport shares.

The sidebar's Leagues tree, the sport overview page (``core.views.sport``) and the league
page's squares read it, so a sport-wide page is added in one place and shows up in all three.
A tool shows only to callers holding its capability in that sport (hosts hold every
capability). A square's league filter carries ``?once=1``: it never replaces the saved filter
of the page it opens (``core.web.saved_filters``).
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial
from urllib.parse import urlencode

from django.db.models import Prefetch
from django.urls import reverse
from django.utils.translation import gettext, gettext_noop

from core.models import Field, League, Stage
from core.roles import Cap
from core.web.saved_filters import ONCE_PARAM, sport_key
from inspection.sports import view_prefixes
from inspection.status import inspected_leagues
from interviews.nav import ORGANIZER_PREFIXES
from soccer.modules import MODULES_LIST

# The Cabinet's team folders: one filter per sport (``sport_key``).
CABINET_LIST = "cabinet"
# The Documents tab's league cards: one filter per sport.
DOCUMENTS_LIST = "documents_hub"
# The Ranking pages: one filter per sport.
RANKING_LIST = "ranking"


@dataclass(frozen=True)
class Tool:
    label: str  # English: the key of its sidebar pin; pages show ``gettext(label)``
    icon: str
    description: str  # one line on the overview card (English); ``%(sport)s``: the sport's name
    url_name: str  # reversible from the tournament slug alone
    prefixes: tuple[str, ...]  # view names of the pages under the tool (highlights it)
    cap: Cap | None = None  # None: everyone
    filter_key: str | None = (
        None  # core.web.saved_filters list key: the sidebar dots a saved filter
    )
    query: str = ""  # appended to the link, for a page several sports share ("?sport=soccer")
    #: More view-name prefixes, read when asked: what a sport registers after this table is built.
    more_prefixes: Callable[[], tuple[str, ...]] | None = None
    tab_pages: bool = False  # the tool is one page with tabs: the topbar trail ends at the tool
    #: The query that opens the tool's page on these leagues alone; None: no square on a league page.
    league_query: Callable[[list[League]], str] | None = None
    #: Whether the tool is set up for a league: its square on the league page shows only then.
    available: Callable[[League], bool] = lambda league: True
    by_league: bool = (
        False  # the sport square lists the sport's leagues too (a page without ?sport=)
    )
    league_only: bool = False  # a page of one league (its abbrev in the URL): no sport square
    league_cap: Cap | None = None  # another capability that opens the league square too

    def url(self, slug: str, leagues=()) -> str:
        query = _once(self.league_query(leagues)) if self.by_league else self.query
        return reverse(self.url_name, kwargs={"slug": slug}) + query

    def league_url(self, slug: str, league) -> str:
        kwargs = {"slug": slug, "abbrev": league.abbrev} if self.league_only else {"slug": slug}
        return reverse(self.url_name, kwargs=kwargs) + _once(self.league_query([league]))

    def reach(self, view_name: str, page_sport: str | None = None, sport: str | None = None) -> int:
        """How long the tool's longest prefix that ``view_name`` starts with is (0: the page is
        not under the tool). A tool with a ``query`` is a page several sports share, so it also
        needs the page to be about ``sport`` (its league or ``?sport=``)."""
        if self.query and page_sport != sport:
            return 0
        prefixes = self.prefixes + (self.more_prefixes() if self.more_prefixes else ())
        return max((len(p) for p in prefixes if view_name.startswith(p)), default=0)


def owning_tool(sport, view_name: str, page_sport: str | None = None) -> Tool | None:
    """The sport's tool a page is under: the longest matching prefix wins (the match page
    ``soccer:match_schedule`` is Schedule's, not Enter results' ``soccer:match_``)."""
    reach, best = max(
        ((tool.reach(view_name, page_sport, sport.key), tool) for tool in sport.tools),
        key=lambda pair: pair[0],
        default=(0, None),
    )
    return best if reach else None


@dataclass(frozen=True)
class Sport:
    key: str
    icon: str
    landing: str | None  # the overview page; None: the sport has none yet
    sections: frozenset[str]  # core.web.nav_sections keys filed under the sport
    tools: tuple[Tool, ...] = ()

    @property
    def label(self) -> str:
        return League.Type(self.key).label

    def url(self, slug: str) -> str | None:
        return reverse(self.landing, kwargs={"slug": slug}) if self.landing else None


def _query(**params) -> str:
    """``?a=1&b=2&b=3``: the non-empty ``params``, a list repeated."""
    query = urlencode({key: value for key, value in params.items() if value}, doseq=True)
    return f"?{query}" if query else ""


def _once(query: str) -> str:
    """A square's league filter: for that visit only, never saved over the page's own."""
    return f"{query}&{ONCE_PARAM}=1" if query else query


def _pks(leagues) -> list[int]:
    return [league.pk for league in leagues]


def _in_sport(sport: str) -> Callable[[list[League]], str]:
    """The query of a page several sports share, on these leagues of ``sport``."""
    return lambda leagues: _query(sport=sport, league=_pks(leagues))


def _teams() -> Tool:
    """The tournament's Teams page, filtered to the sport's leagues (it has no ``?sport=``)."""
    return Tool(
        gettext_noop("Teams"),
        "👥",
        gettext_noop("Teams and their contacts; add teams or import them from a CSV."),
        "tournament:team_list_all",
        (),
        Cap.SCHEDULE_VIEW,  # the Teams page is for staff, as the sidebar's Teams entry (VA-01)
        league_query=lambda leagues: _query(league=_pks(leagues)),
        by_league=True,
    )


def _soccer_schedule() -> Tool:
    return Tool(
        gettext_noop("Schedule"),
        "▤",
        gettext_noop("Every soccer match by day, with fields and referees. Prints cleanly."),
        "soccer:schedule",
        ("soccer:schedule", "soccer:match_schedule"),
        # The schedule filters by abbreviation.
        league_query=lambda leagues: _query(league=[lg.abbrev for lg in leagues]),
    )


def _document_tools(sport: str) -> tuple[Tool, ...]:
    """Documents and the Cabinet: one page each for every sport, opened for this sport."""
    return (
        Tool(
            gettext_noop("Documents"),
            "📄",
            gettext_noop("Documents, templates and their settings per league."),
            "documents:hub",
            ("documents:",),
            Cap.DOCS_CONFIGURE,
            filter_key=sport_key(DOCUMENTS_LIST, sport),
            query=f"?sport={sport}",
            league_query=_in_sport(sport),
            available=lambda league: league.documents.exists(),
        ),
        Tool(
            gettext_noop("Cabinet"),
            "📁",
            gettext_noop("Files shared with leagues and teams."),
            "cabinet:browse",
            ("cabinet:",),
            Cap.TEAM_RESOURCES,
            filter_key=sport_key(CABINET_LIST, sport),
            query=f"?sport={sport}",
            league_query=_in_sport(sport),
        ),
    )


def _inspection(sport: str) -> Tool:
    """The Inspection hub opened for this sport: inspections, checklists, setup and the sport's
    own pages (its hooks, read when asked: the sports register after this table is built).
    Inspectors (``inspection.record``) have "My inspections" in the sidebar instead."""
    return Tool(
        gettext_noop("Inspection"),
        "🔍",
        gettext_noop(
            "How each league's robots are inspected: its checklists, points and settings."
        ),
        "inspection:hub",
        ("inspection:",),
        Cap.LEAGUE_CONFIGURE,
        query=f"?sport={sport}",
        more_prefixes=partial(view_prefixes, sport),
        league_query=_in_sport(sport),
        # The hub's own test: a setup with no active point is not offered there.
        available=lambda league: bool(inspected_leagues([league])),
        league_cap=Cap.INSPECTION_RECORD,  # inspectors open the hub on their league
    )


def _interviews(sport: str) -> Tool:
    """The Interviews page opened for this sport: each league's interview, its interviewers,
    the scoring status and the templates. Interviewers have "My interviews" in the sidebar."""
    return Tool(
        gettext_noop("Interviews"),
        "🎤",
        gettext_noop(
            "Team interviews: each league's rubric and settings, interviewers and scores."
        ),
        "interviews:hub",
        ORGANIZER_PREFIXES,
        Cap.INTERVIEWS_CONFIGURE,
        query=f"?sport={sport}",
    )


def _people(sport: str) -> Tool:
    return Tool(
        gettext_noop("People"),
        "🙋",
        gettext_noop("People whose league is %(sport)s, and their roles."),
        f"{sport}:people",
        (f"{sport}:people",),
        Cap.VOLUNTEERS_MANAGE,
    )


def _ranking(sport: str) -> Tool:
    """The sport's Ranking page (Overall, runs or matches, documents), per league."""
    return Tool(
        gettext_noop("Ranking"),
        "🏆",
        gettext_noop("Each league's Overall ranking and how it is made up."),
        f"{sport}:ranking_overall",
        (f"{sport}:ranking_",),
        Cap.LEAGUE_CONFIGURE,
        filter_key=sport_key(RANKING_LIST, sport),
        tab_pages=True,
        league_query=lambda leagues: _query(league=_pks(leagues)),
    )


def _locations(sport: str) -> Tool:
    """The Fields & rooms page opened on the sport's fields (``?sport=``)."""
    return Tool(
        gettext_noop("Fields & rooms"),
        "📍",
        gettext_noop("The %(sport)s fields and the rooms, on the calendar."),
        "tournament:locations",
        ("tournament:locations",),
        Cap.LEAGUE_CONFIGURE,
        query=f"?sport={sport}",
        # The page's Show picks: the fields serving each league.
        league_query=lambda leagues: _query(
            sport=sport, show=",".join(f"{Field.group_for(lg)}:{lg.pk}" for lg in leagues)
        ),
    )


# Rescue, OnStage, Soccer: the order the sidebar, pickers and filters list the sports in.
SPORTS: tuple[Sport, ...] = (
    Sport(
        League.Type.RESCUE,
        "△",
        "rescue:landing",
        frozenset({"rescue"}),
        (
            _teams(),
            _locations(League.Type.RESCUE),
            _inspection(League.Type.RESCUE),
            _interviews(League.Type.RESCUE),
            _ranking(League.Type.RESCUE),
            *_document_tools(League.Type.RESCUE),
            _people(League.Type.RESCUE),
        ),
    ),
    Sport(
        League.Type.ONSTAGE,
        "◇",
        "onstage:landing",
        frozenset({"onstage"}),
        (
            _teams(),
            Tool(
                gettext_noop("Schedule"),
                "▤",
                gettext_noop("Every OnStage item on the calendar."),
                "tournament:calendar",
                (),
                Cap.SCHEDULE_VIEW,
                # The calendar's chips: the other sports hidden; ``?league=`` keeps one league.
                query="?hide=d:rescue,d:soccer",
                league_query=lambda leagues: _query(league=_pks(leagues)),
            ),
            Tool(
                gettext_noop("Fields & rooms"),
                "📍",
                gettext_noop("The rooms and other locations OnStage uses, on the calendar."),
                "tournament:locations",
                ("tournament:locations",),
                Cap.LEAGUE_CONFIGURE,
                query="?sport=onstage",
            ),
            _people(League.Type.ONSTAGE),
            *_document_tools(League.Type.ONSTAGE),
        ),
    ),
    Sport(
        League.Type.SOCCER,
        "○",
        "soccer:landing",
        frozenset({"soccer", "referees", "results", "inspection", "modules"}),
        (
            _teams(),
            Tool(
                gettext_noop("Enter results"),
                "📝",
                gettext_noop("The results desk for every soccer match."),
                "soccer:results_entry",
                ("soccer:results_entry", "soccer:dashboard_jump_to_match", "soccer:match_"),
                Cap.RESULTS_ENTER,
            ),
            _soccer_schedule(),
            Tool(
                gettext_noop("Standings"),
                "▦",
                gettext_noop("The league's standings, stage by stage."),
                "soccer:league_standings",
                (),
                league_query=lambda leagues: "",
                league_only=True,
            ),
            _locations(League.Type.SOCCER),
            Tool(
                gettext_noop("Referees"),
                "🚩",
                gettext_noop("Roster, league eligibility and availability."),
                "tournament:referee_list",
                ("tournament:referee_",),
                filter_key="referees",
            ),
            Tool(
                gettext_noop("Modules"),
                "📡",
                gettext_noop(
                    "The communication modules (MAC address, team, robot) of the soccer robots."
                ),
                "soccer:modules",
                ("soccer:module",),
                Cap.INSPECTION_RECORD,
                filter_key=sport_key(MODULES_LIST, League.Type.SOCCER),
            ),
            _ranking(League.Type.SOCCER),
            _inspection(League.Type.SOCCER),
            _interviews(League.Type.SOCCER),
            *_document_tools(League.Type.SOCCER),
            _people(League.Type.SOCCER),
        ),
    ),
)
SPORTS_BY_KEY = {sport.key: sport for sport in SPORTS}


def ordered_sports(preferred=()) -> list[Sport]:
    """``SPORTS`` in a user's order: the ``preferred`` keys first, the rest as defined."""
    keys = [key for key in dict.fromkeys(preferred) if key in SPORTS_BY_KEY]
    keys += [sport.key for sport in SPORTS if sport.key not in keys]
    return [SPORTS_BY_KEY[key] for key in keys]


def reorder_sports(preferred, moved) -> list[str]:
    """The full order after the user dragged the sports shown to them into ``moved``.

    A tournament shows only its own sports, so ``moved`` may be a subset: those take
    their new order within the slots they held, the others stay where they were.
    """
    keys = [sport.key for sport in ordered_sports(preferred)]
    shown = iter(moved)
    return [next(shown) if key in moved else key for key in keys]


@dataclass(frozen=True)
class ToolLink:
    key: str  # the tool's English label: what a sidebar pin is stored under
    label: str
    icon: str
    description: str
    url: str
    active: bool
    filter_key: str | None = None


def _link(sport: Sport, tool: Tool, url: str, active=False, filter_key=None) -> ToolLink:
    description = gettext(tool.description) % {"sport": sport.label}
    return ToolLink(
        tool.label, gettext(tool.label), tool.icon, description, url, active, filter_key
    )


def tool_links(
    sport: Sport,
    caps,
    *,
    slug: str,
    leagues=(),
    view_name: str = "",
    page_sport: str | None = None,
) -> list[ToolLink]:
    """The sport's tools the caller may open, linked for this tournament (``leagues``: the
    sport's, for a tool filtered by league)."""
    owner = owning_tool(sport, view_name, page_sport)
    return [
        _link(sport, tool, tool.url(slug, leagues), tool is owner, tool.filter_key)
        for tool in sport.tools
        if not tool.league_only
        and (leagues or not tool.by_league)  # no leagues: no filter, so no Teams square
        and (tool.cap is None or tool.cap in caps)
    ]


def league_tool_links(sport: Sport, caps, *, slug: str, league, open_tools=True) -> list[ToolLink]:
    """The squares of a league page: the sport's tools with a per-league page that the caller
    may open (``caps``: theirs in the league; ``open_tools`` False drops the tools of everyone)
    and that are set up for the league, each linked to its page filtered to the league."""
    return [
        _link(sport, tool, tool.league_url(slug, league))
        for tool in sport.tools
        if tool.league_query is not None
        and (tool.cap in caps or tool.league_cap in caps if tool.cap else open_tools)
        and tool.available(league)
    ]


# Section keys (core.web.nav_sections) that belong to a sport even without a league in the URL.
_SECTION_SPORT = {key: sport.key for sport in SPORTS for key in sport.sections}


def page_sport(league, section_key) -> str | None:
    """The sport the page belongs to, from its league (if any) or its section."""
    return league.league_type if league is not None else _SECTION_SPORT.get(section_key)


def stage_url(slug: str, league, stage, league_caps, *, public: bool = False) -> str:
    """A stage's own page: rescue's stage page; soccer's Progress (staff) or Standings.

    ``public``: the caller is the public in this league (``PublicOrMemberMixin.public_in_league``),
    so the stage pages answer 404: link the league's full standings, which holds its table."""
    kwargs = {"slug": slug, "abbrev": league.abbrev, "pk": stage.pk}
    if public:
        return reverse("soccer:league_standings", kwargs={"slug": slug, "abbrev": league.abbrev})
    if stage.league_app == "rescue":
        return reverse("rescue:stage", kwargs=kwargs)
    name = "soccer:stage_progress" if Cap.SCHEDULE_VIEW in league_caps else "soccer:stage_standings"
    return reverse(name, kwargs=kwargs)


# A league's stages, loaded once for the sidebar tree and the sport overview.
STAGES_PREFETCH = Prefetch("stages", queryset=Stage.objects.order_by("order"), to_attr="nav_stages")


def link_stages(slug: str, league, league_caps, *, public: bool = False) -> None:
    """Give each of the league's ``nav_stages`` the ``nav_url`` of its own page."""
    for stage in league.nav_stages:
        stage.nav_url = stage_url(slug, league, stage, league_caps, public=public)


# A stage's own pages: either one marks the stage's sidebar link (and ends its topbar crumb),
# whichever it points to.
_STAGE_PAGES = frozenset({"rescue:stage", "soccer:stage_progress", "soccer:stage_standings"})


@dataclass(frozen=True)
class NavSport:
    sport: Sport
    url: str | None
    active: bool  # the current page is the overview itself
    current: bool  # the current page sits anywhere in this group
    tools: list[ToolLink]
    leagues: list


def sport_tree(
    leagues,
    *,
    slug,
    view_name,
    section_key,
    current_league,
    stage_pk,
    caps_for,
    order=(),
    sport_filter=None,
) -> list[NavSport]:
    """The sidebar groups for ``leagues`` (ordered, with ``nav_stages`` and ``nav_caps``).

    Only sports with a league get a group, in the user's ``order``. ``current_league`` is
    the page's league (one of ``leagues``, or None); ``sport_filter`` is the page's ``?sport=``. Sets ``league.nav_current`` and each
    stage's ``nav_url`` and ``nav_active``; runs no queries.
    """
    view_name = view_name or ""
    page_sport = current_league.league_type if current_league is not None else sport_filter
    groups = []
    for sport in ordered_sports(order):
        members = [league for league in leagues if league.league_type == sport.key]
        if not members:
            continue
        for league in members:
            league.nav_current = league is current_league
            link_stages(slug, league, league.nav_caps, public=getattr(league, "nav_public", False))
            on_stage_page = league.nav_current and view_name in _STAGE_PAGES
            for stage in league.nav_stages:
                stage.nav_active = on_stage_page and stage.pk == stage_pk
        # A page of a shared app (documents, cabinet) marks only its own league's sport.
        own_page = current_league is None or current_league.league_type == sport.key
        tools = tool_links(
            sport,
            caps_for(sport.key),
            slug=slug,
            leagues=members,
            view_name=view_name if own_page else "",
            page_sport=page_sport,
        )
        active = view_name == sport.landing
        groups.append(
            NavSport(
                sport=sport,
                url=sport.url(slug),
                active=active,
                current=active
                or section_key in sport.sections
                or any(tool.active for tool in tools)
                or any(league.nav_current for league in members),
                tools=tools,
                leagues=members,
            )
        )
    return groups

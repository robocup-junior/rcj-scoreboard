"""One table of the sports: their overview page and the tools every league of a sport shares.

The sidebar's Leagues tree and the sport overview page (``core.views.sport``) both read
it, so a sport-wide page is added in one place and shows up in both. A tool shows only
to callers holding its capability in that sport (hosts hold every capability).
"""

from collections.abc import Callable
from dataclasses import dataclass
from functools import partial

from django.db.models import Prefetch
from django.urls import reverse

from core.models import League, Stage
from core.roles import Cap
from core.saved_filters import sport_key
from inspection.sports import view_prefixes
from interviews.nav import ORGANIZER_PREFIXES
from soccer.modules import MODULES_LIST

# The Cabinet's team folders: one filter per sport (``sport_key``).
CABINET_LIST = "cabinet"
# The Ranking pages: one filter per sport.
RANKING_LIST = "ranking"


@dataclass(frozen=True)
class Tool:
    label: str
    icon: str
    description: str  # one line on the overview card
    url_name: str  # reversible from the tournament slug alone
    prefixes: tuple[str, ...]  # view names of the pages under the tool (highlights it)
    cap: Cap | None = None  # None: everyone
    filter_key: str | None = None  # core.saved_filters list key: the sidebar dots a saved filter
    query: str = ""  # appended to the link, for a page several sports share ("?sport=soccer")
    #: More view-name prefixes, read when asked: what a sport registers after this table is built.
    more_prefixes: Callable[[], tuple[str, ...]] | None = None
    tab_pages: bool = False  # the tool is one page with tabs: the topbar trail ends at the tool

    def url(self, slug: str) -> str:
        return reverse(self.url_name, kwargs={"slug": slug}) + self.query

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
    sections: frozenset[str]  # core.nav_sections keys filed under the sport
    tools: tuple[Tool, ...] = ()

    @property
    def label(self) -> str:
        return League.Type(self.key).label

    def url(self, slug: str) -> str | None:
        return reverse(self.landing, kwargs={"slug": slug}) if self.landing else None


def _document_tools(sport: str) -> tuple[Tool, ...]:
    """Documents and the Cabinet: one page each for every sport, opened for this sport."""
    return (
        Tool(
            "Documents",
            "📄",
            "Documents, templates and their settings per league.",
            "documents:hub",
            ("documents:",),
            Cap.DOCS_CONFIGURE,
            query=f"?sport={sport}",
        ),
        Tool(
            "Cabinet",
            "📁",
            "Files shared with leagues and teams.",
            "cabinet:browse",
            ("cabinet:",),
            Cap.TEAM_RESOURCES,
            filter_key=sport_key(CABINET_LIST, sport),
            query=f"?sport={sport}",
        ),
    )


def _inspection(sport: str) -> Tool:
    """The Inspection hub opened for this sport: inspections, checklists, setup and the sport's
    own pages (its hooks, read when asked: the sports register after this table is built).
    Inspectors (``inspection.record``) have "My inspections" in the sidebar instead."""
    return Tool(
        "Inspection",
        "🔍",
        "How each league's robots are inspected: its checklists, points and settings.",
        "inspection:hub",
        ("inspection:",),
        Cap.LEAGUE_CONFIGURE,
        query=f"?sport={sport}",
        more_prefixes=partial(view_prefixes, sport),
    )


def _interviews(sport: str) -> Tool:
    """The Interviews page opened for this sport: each league's interview, its interviewers,
    the scoring status and the templates. Interviewers have "My interviews" in the sidebar."""
    return Tool(
        "Interviews",
        "🎤",
        "Team interviews: each league's rubric and settings, interviewers and scores.",
        "interviews:hub",
        ORGANIZER_PREFIXES,
        Cap.INTERVIEWS_CONFIGURE,
        query=f"?sport={sport}",
    )


def _volunteers(sport: str) -> Tool:
    return Tool(
        "Volunteers",
        "🙋",
        f"Volunteers whose league is {League.Type(sport).label}, and their roles.",
        f"{sport}:volunteers",
        (f"{sport}:volunteers",),
        Cap.VOLUNTEERS_MANAGE,
    )


def _ranking(sport: str) -> Tool:
    """The sport's Ranking page (Overall, runs or matches, documents), per league."""
    return Tool(
        "Ranking",
        "🏆",
        "Each league's Overall ranking and how it is made up.",
        f"{sport}:ranking_overall",
        (f"{sport}:ranking_",),
        Cap.LEAGUE_CONFIGURE,
        filter_key=sport_key(RANKING_LIST, sport),
        tab_pages=True,
    )


def _locations(sport: str) -> Tool:
    """The Fields & rooms page opened on the sport's fields (``?sport=``)."""
    return Tool(
        "Fields & rooms",
        "📍",
        f"The {League.Type(sport).label} fields and the rooms, on the calendar.",
        "tournament:locations",
        ("tournament:locations",),
        Cap.LEAGUE_CONFIGURE,
        query=f"?sport={sport}",
    )


# Rescue, OnStage, Soccer: the order the sidebar, pickers and filters list the sports in.
SPORTS: tuple[Sport, ...] = (
    Sport(
        League.Type.RESCUE,
        "△",
        "rescue:landing",
        frozenset({"rescue"}),
        (
            Tool(
                "Rounds",
                "📌",
                "Rounds shared by every Rescue league.",
                "rescue:rounds",
                ("rescue:round",),
                Cap.LEAGUE_CONFIGURE,
            ),
            _locations(League.Type.RESCUE),
            _inspection(League.Type.RESCUE),
            _interviews(League.Type.RESCUE),
            _ranking(League.Type.RESCUE),
            *_document_tools(League.Type.RESCUE),
            _volunteers(League.Type.RESCUE),
        ),
    ),
    Sport(League.Type.ONSTAGE, "◇", None, frozenset(), _document_tools(League.Type.ONSTAGE)),
    Sport(
        League.Type.SOCCER,
        "○",
        "soccer:landing",
        frozenset({"soccer", "referees", "results", "inspection", "modules"}),
        (
            Tool(
                "Enter results",
                "📝",
                "The results desk for every soccer match.",
                "soccer:results_entry",
                ("soccer:results_entry", "soccer:dashboard_jump_to_match", "soccer:match_"),
                Cap.RESULTS_ENTER,
            ),
            Tool(
                "Schedule",
                "▤",
                "Every soccer match by day, with fields and referees. Prints cleanly.",
                "soccer:schedule",
                ("soccer:schedule", "soccer:match_schedule"),
            ),
            _locations(League.Type.SOCCER),
            Tool(
                "Referees",
                "🚩",
                "Roster, league eligibility and availability.",
                "tournament:referee_list",
                ("tournament:referee_",),
                filter_key="referees",
            ),
            Tool(
                "Modules",
                "📡",
                "The communication modules (MAC address, team, robot) of the soccer robots.",
                "soccer:modules",
                ("soccer:module",),
                Cap.INSPECTION_RECORD,
                filter_key=sport_key(MODULES_LIST, League.Type.SOCCER),
            ),
            _ranking(League.Type.SOCCER),
            _inspection(League.Type.SOCCER),
            _interviews(League.Type.SOCCER),
            *_document_tools(League.Type.SOCCER),
            _volunteers(League.Type.SOCCER),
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
    label: str
    icon: str
    description: str
    url: str
    active: bool
    filter_key: str | None = None


def tool_links(
    sport: Sport, caps, *, slug: str, view_name: str = "", page_sport: str | None = None
) -> list[ToolLink]:
    """The sport's tools the caller may open, linked for this tournament."""
    owner = owning_tool(sport, view_name, page_sport)
    return [
        ToolLink(
            tool.label,
            tool.icon,
            tool.description,
            tool.url(slug),
            tool is owner,
            tool.filter_key,
        )
        for tool in sport.tools
        if tool.cap is None or tool.cap in caps
    ]


# Section keys (core.nav_sections) that belong to a sport even without a league in the URL.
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

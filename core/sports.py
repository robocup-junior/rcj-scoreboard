"""One table of the sports: their overview page and the tools every league of a sport shares.

The sidebar's Leagues tree and the sport overview page (``core.views.sport``) both read
it, so a sport-wide page is added in one place and shows up in both. A tool shows only
to callers holding its capability in that sport (hosts hold every capability).
"""

from dataclasses import dataclass

from django.db.models import Prefetch
from django.urls import reverse

from core.models import League, Stage
from core.roles import Cap
from core.saved_filters import sport_key

# core.saved_filters list keys of the Documents tabs (one filter per sport each).
STATUS_LIST = "documents_status"
STATUS_REVIEWERS_LIST = "documents_status_reviewers"
REVIEWERS_LIST = "documents_reviewers"
RANKING_LIST = "documents_ranking"
# The Templates tab (one filter for the tournament's templates and the library under them) and
# the site library (no tournament).
TYPES_LIST = "documents_types"
SITE_TYPES_LIST = "documents_site_types"
# The Cabinet's team folders: one filter per sport (``sport_key``).
CABINET_LIST = "cabinet"

# The tab bar of the Documents area: (key, label, view name), in tab order. A tab is one view of
# the Documents page, not a page below it, so the topbar trail ends at Documents on every one.
DOCUMENTS_TABS = (
    ("items", "Documents", "documents:hub"),
    ("submissions", "Status", "documents:submissions"),
    ("reviewers", "Reviewers", "documents:reviewers"),
    ("ranking", "Ranking", "documents:ranking"),
    ("types", "Templates", "documents:tournament_types"),
)
DOCUMENTS_TAB_VIEWS = frozenset(name for _, _, name in DOCUMENTS_TABS)


@dataclass(frozen=True)
class Tool:
    label: str
    icon: str
    description: str  # one line on the overview card
    url_name: str  # reversible from the tournament slug alone
    prefixes: tuple[str, ...]  # view names of the pages under the tool (highlights it)
    cap: Cap | None = None  # None: everyone who can see the tournament
    filter_key: str | None = None  # core.saved_filters list key: the sidebar dots a saved filter
    query: str = ""  # appended to the link, for a page several sports share ("?sport=soccer")

    def url(self, slug: str) -> str:
        return reverse(self.url_name, kwargs={"slug": slug}) + self.query

    def owns(self, view_name: str, page_sport: str | None = None, sport: str | None = None) -> bool:
        """Whether the page is under the tool. A tool with a ``query`` is a page several sports
        share, so it also needs the page to be about ``sport`` (its league or ``?sport=``)."""
        return view_name.startswith(self.prefixes) and (not self.query or page_sport == sport)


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
    """Documents, the Cabinet and Surveys: one page each for every sport, opened for this sport."""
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
        Tool(
            "Surveys",
            "📋",
            "Questionnaires teams answer from their portal.",
            "surveys:list",
            ("surveys:",),
            Cap.TEAM_RESOURCES,
            query=f"?sport={sport}",
        ),
    )


def _inspection() -> Tool:
    """The one Inspection settings page (robots per team and inspection points of every league)."""
    return Tool(
        "Inspection",
        "🔍",
        "How each league's robots are inspected: its inspection points and checklists.",
        "tournament:setup_inspection",
        ("tournament:setup_inspection", "soccer:inspection_profile", "soccer:inspection_items"),
        Cap.LEAGUE_CONFIGURE,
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
            Tool(
                "Fields",
                "📍",
                "The arenas rescue runs are played on.",
                "rescue:fields",
                ("rescue:field",),
                Cap.LEAGUE_CONFIGURE,
            ),
            _inspection(),
            *_document_tools(League.Type.RESCUE),
            _volunteers(League.Type.RESCUE),
        ),
    ),
    Sport(League.Type.ONSTAGE, "◇", None, frozenset(), _document_tools(League.Type.ONSTAGE)),
    Sport(
        League.Type.SOCCER,
        "○",
        "soccer:landing",
        frozenset({"soccer", "referees", "results", "inspection", "award"}),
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
                ("soccer:schedule",),
            ),
            Tool(
                "Referees",
                "🚩",
                "Roster, league eligibility and availability.",
                "tournament:referee_list",
                ("tournament:referee_",),
                filter_key="referees",
            ),
            Tool(
                "Award ranking",
                "🏆",
                "Each league's award ranking and the interview, sportsmanship and community scores.",
                "soccer:award_landing",
                ("soccer:award_",),
                Cap.DOCS_REVIEW,
            ),
            _inspection(),
            Tool(
                "Soccer communication modules",
                "🔧",
                "Which communication module (by MAC address) belongs to which team.",
                "soccer:inspection_modules",
                ("soccer:inspection_module",),
                Cap.SOCCER_INSPECT,
            ),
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
    return [
        ToolLink(
            tool.label,
            tool.icon,
            tool.description,
            tool.url(slug),
            tool.owns(view_name, page_sport, sport.key),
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


def stage_url(slug: str, league, stage, league_caps) -> str:
    """A stage's own page: rescue's stage page; soccer's Progress (staff) or Standings."""
    kwargs = {"slug": slug, "abbrev": league.abbrev, "pk": stage.pk}
    if stage.league_app == "rescue":
        return reverse("rescue:stage", kwargs=kwargs)
    name = "soccer:stage_progress" if Cap.SCHEDULE_VIEW in league_caps else "soccer:stage_standings"
    return reverse(name, kwargs=kwargs)


# A league's stages, loaded once for the sidebar tree and the sport overview.
STAGES_PREFETCH = Prefetch("stages", queryset=Stage.objects.order_by("order"), to_attr="nav_stages")


def link_stages(slug: str, league, league_caps) -> None:
    """Give each of the league's ``nav_stages`` the ``nav_url`` of its own page."""
    for stage in league.nav_stages:
        stage.nav_url = stage_url(slug, league, stage, league_caps)


# A stage's own pages: either one marks the stage's sidebar link (and ends its topbar crumb),
# whichever it points to.
STAGE_PAGES = frozenset({"rescue:stage", "soccer:stage_progress", "soccer:stage_standings"})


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
            link_stages(slug, league, league.nav_caps)
            on_stage_page = league.nav_current and view_name in STAGE_PAGES
            for stage in league.nav_stages:
                stage.nav_active = on_stage_page and stage.pk == stage_pk
        # A page of a shared app (documents, cabinet, surveys) marks only its own league's sport.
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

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


@dataclass(frozen=True)
class Tool:
    label: str
    icon: str
    description: str  # one line on the overview card
    url_name: str  # reversible from the tournament slug alone
    prefixes: tuple[str, ...]  # view names of the pages under the tool (highlights it)
    cap: Cap | None = None  # None: everyone who can see the tournament
    filter_key: str | None = None  # core.saved_filters list key: the sidebar dots a saved filter

    def url(self, slug: str) -> str:
        return reverse(self.url_name, kwargs={"slug": slug})

    def owns(self, view_name: str) -> bool:
        return view_name.startswith(self.prefixes)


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
            Tool(
                "Documents",
                "📄",
                "Documents, reviewers and review status per league.",
                "rescue:document_admin",
                ("rescue:document_",),
                Cap.DOCS_CONFIGURE,
            ),
            Tool(
                "Cabinet",
                "📁",
                "Files shared with leagues and teams.",
                "rescue:cabinet_browse",
                ("rescue:cabinet_",),
                Cap.TEAM_RESOURCES,
            ),
            Tool(
                "Reservations",
                "📅",
                "Slots teams book from their portal (interviews, inspections).",
                "rescue:reservation_list",
                ("rescue:reservation_",),
                Cap.RESCUE_TEAM_SERVICES,
            ),
            Tool(
                "Surveys",
                "📋",
                "Questionnaires teams answer from their portal.",
                "rescue:survey_list",
                ("rescue:survey_",),
                Cap.TEAM_RESOURCES,
            ),
            _inspection(),
            _volunteers(League.Type.RESCUE),
        ),
    ),
    Sport(League.Type.ONSTAGE, "◇", None, frozenset()),
    Sport(
        League.Type.SOCCER,
        "○",
        "soccer:landing",
        frozenset({"soccer", "referees", "results", "inspection"}),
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
            _inspection(),
            Tool(
                "Soccer communication modules",
                "🔧",
                "Which communication module (by MAC address) belongs to which team.",
                "soccer:inspection_modules",
                ("soccer:inspection_module",),
                Cap.SOCCER_INSPECT,
            ),
            Tool(
                "Documents",
                "📄",
                "Team description papers, posters, videos and journals: setup per league.",
                "materials:hub",
                ("materials:",),
                Cap.DOCS_CONFIGURE,
            ),
            Tool(
                "Cabinet",
                "📁",
                "Files shared with everyone, with the soccer teams, leagues and teams.",
                "materials:cabinet_browse",
                ("materials:cabinet_", "rescue:cabinet_"),
                Cap.TEAM_RESOURCES,
            ),
            Tool(
                "Surveys",
                "📋",
                "Questionnaires teams answer from their portal (for example for the community award).",
                "rescue:survey_list",
                ("rescue:survey_",),
                Cap.TEAM_RESOURCES,
            ),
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


def tool_links(sport: Sport, caps, *, slug: str, view_name: str = "") -> list[ToolLink]:
    """The sport's tools the caller may open, linked for this tournament."""
    return [
        ToolLink(
            tool.label,
            tool.icon,
            tool.description,
            tool.url(slug),
            tool.owns(view_name),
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


# A stage's own pages: either one marks the stage's sidebar link, whichever it points to.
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
    leagues, *, slug, view_name, section_key, current_league, stage_pk, caps_for, order=()
) -> list[NavSport]:
    """The sidebar groups for ``leagues`` (ordered, with ``nav_stages`` and ``nav_caps``).

    Only sports with a league get a group, in the user's ``order``. ``current_league`` is
    the page's league (one of ``leagues``, or None). Sets ``league.nav_current`` and each
    stage's ``nav_url`` and ``nav_active``; runs no queries.
    """
    view_name = view_name or ""
    groups = []
    for sport in ordered_sports(order):
        members = [league for league in leagues if league.league_type == sport.key]
        if not members:
            continue
        for league in members:
            league.nav_current = league is current_league
            link_stages(slug, league, league.nav_caps)
            on_stage_page = league.nav_current and view_name in _STAGE_PAGES
            for stage in league.nav_stages:
                stage.nav_active = on_stage_page and stage.pk == stage_pk
        tools = tool_links(sport, caps_for(sport.key), slug=slug, view_name=view_name)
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

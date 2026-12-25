"""A tournament's leagues: creating them from catalog rows, and what keeps one from being deleted."""

from django.db.models import Count, Max, OuterRef, Q

from core.fields import types as field_types
from core.league_apps import sport_app
from core.league_catalog import CatalogLeague
from core.models import (
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    League,
)
from core.sports import SPORTS_BY_KEY
from soccer.models import Match


def _scoring_for(entry: CatalogLeague) -> dict:
    """The soccer scoring a new soccer league starts with (the Add league form shows the same);
    other types keep it empty. A bye credits the row's goals: 10, or 3 for SuperTeam."""
    if entry.league_type != League.Type.SOCCER:
        return {}
    return {
        "points_win": SOCCER_POINTS_WIN_DEFAULT,
        "points_draw": SOCCER_POINTS_DRAW_DEFAULT,
        "points_loss": SOCCER_POINTS_LOSS_DEFAULT,
        "bye_home_goals": entry.bye_home_goals,
    }


def create_catalog_leagues(tournament, entries: list[CatalogLeague]) -> list[League]:
    """Append a league for each of ``entries`` after the tournament's existing ones.

    The league gets the row's name, code, type, ``catalog_key`` and table type, and its
    inspection profile (the checklist of its category). One row at a time, so each reaches the
    audit log. The caller holds the tournament lock (``core.archive.lock_tournament``) inside
    its transaction and has checked that no entry's league or code exists yet.
    """
    start = (tournament.leagues.aggregate(m=Max("order"))["m"] or 0) + 1
    created = []
    for order, entry in enumerate(entries, start=start):
        # The standard list names a field type by code; a standard type the organizers deleted
        # comes back when a league needs it.
        if entry.table_type:
            field_types.ensure_code(tournament, entry.table_type)
        league = League.objects.create(
            tournament=tournament,
            name=entry.name,
            abbrev=entry.abbrev,
            order=order,
            league_type=entry.league_type,
            catalog_key=entry.key,
            table_type=entry.table_type,
            **_scoring_for(entry),
        )
        sport_app(league.league_type).provision(league, entry=entry, subleague=entry.subleague)
        created.append(league)
    return created


# --- in use ------------------------------------------------------------------------------------


def with_usage(leagues):
    """Annotate the counts :func:`usage_note` reads."""
    # A bracket planned ahead has match rows with no team in them: not data yet.
    planned = Q(
        stages__matches__status=Match.Status.SCHEDULED,
        stages__matches__is_bye=False,
        stages__matches__home_team__isnull=True,
        stages__matches__away_team__isnull=True,
    )

    # Use one subquery per count. A single join would pair each team with
    # every stage entry and match on each dashboard visit.
    def count_rows(path, *, where=None):
        league = League.objects.filter(pk=OuterRef("pk")).values("pk")
        return league.annotate(total=Count(path, filter=where)).values("total")

    return leagues.annotate(
        team_count=count_rows("teams"),
        entry_count=count_rows("stages__entries"),
        match_count=count_rows("stages__matches", where=~planned),
        run_count=count_rows("stages__rescue_runs"),
        map_count=count_rows("stages__rescue_maps"),
    )


def usage_note(league) -> str:
    """Why ``league`` (from :func:`with_usage`) must not be deleted, "" when nothing hangs off it.

    Only data counts: teams, stage entries, matches played or set up, Rescue runs and
    designed Rescue maps. Stages that were provisioned or planned but hold none of those
    do not, and go with the league.
    """
    counts = [
        (league.team_count, "team", "teams"),
        (league.entry_count, "team in a stage", "teams in a stage"),
        (league.match_count, "match", "matches"),
        (league.run_count, "Rescue run", "Rescue runs"),
        (league.map_count, "Rescue map", "Rescue maps"),
    ]
    parts = [f"{n} {one if n == 1 else many}" for n, one, many in counts if n]
    return f"In use: {', '.join(parts)}." if parts else ""


def in_use(league) -> str:
    """:func:`usage_note` of ``league``, counted now."""
    return usage_note(with_usage(League.objects.filter(pk=league.pk)).get())


#: What a wizard or hand-built league can carry besides data: (accessor, singular, plural).
_SETUP_PARTS = [
    ("stages", "stage", "stages"),
    ("fields", "field", "fields"),
    ("referee_eligibilities", "referee eligibility", "referee eligibilities"),
    ("schedule_overrides", "schedule override", "schedule overrides"),
    ("roles", "role", "roles"),
    ("team_events", "calendar item", "calendar items"),
    ("documents", "document", "documents"),
    ("cabinet_files", "cabinet file", "cabinet files"),
]


def setup_summary(league) -> list[str]:
    """What deleting ``league`` would take with it besides data, e.g. ``["3 stages"]``."""
    parts = []
    for accessor, one, many in _SETUP_PARTS:
        if accessor == "stages" and league.league_type == League.Type.RESCUE:
            continue  # the two stages every Rescue league is provisioned with
        related = getattr(league, accessor, None)
        if related is None:
            continue
        n = related.count() if hasattr(related, "count") else 1
        if n:
            parts.append(f"{n} {one if n == 1 else many}")
    return parts


def dashboard_leagues(tournament, *, manage):
    """Only hosts need the usage counts that explain why Delete is disabled."""
    leagues = tournament.leagues.order_by("order", "name")
    if manage:
        leagues = with_usage(leagues)
    else:
        leagues = leagues.annotate(team_count=Count("teams", distinct=True))
    rows = list(leagues.annotate(stage_count=Count("stages", distinct=True)))
    for league in rows:
        league.sport = SPORTS_BY_KEY.get(league.league_type)
        if manage:
            league.in_use = usage_note(league)
    return rows

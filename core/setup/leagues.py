"""Create leagues from catalog rows: the one service the league picker and the setup wizard call."""

from django.db.models import Max

from core.fields import types as field_types
from core.league_catalog import CatalogLeague
from core.models import (
    SOCCER_POINTS_DRAW_DEFAULT,
    SOCCER_POINTS_LOSS_DEFAULT,
    SOCCER_POINTS_WIN_DEFAULT,
    League,
)
from rescue.league_provisioning import provision_rescue_league
from soccer.league_provisioning import provision_catalog_league


def _scoring_for(entry: CatalogLeague) -> dict:
    """The soccer scoring a new soccer league starts with (the Add league form shows the same);
    other types keep it empty. A bye and a forfeit credit the row's goals: 10, or 3 for SuperTeam."""
    if entry.league_type != League.Type.SOCCER:
        return {}
    return {
        "points_win": SOCCER_POINTS_WIN_DEFAULT,
        "points_draw": SOCCER_POINTS_DRAW_DEFAULT,
        "points_loss": SOCCER_POINTS_LOSS_DEFAULT,
        "bye_home_goals": entry.bye_home_goals,
        "forfeit_goals": entry.forfeit_goals,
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
        # comes back when a league needs it (TP-10).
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
        if league.league_type == League.Type.RESCUE:
            # The same call Add league makes: the subleague and the two stages every Rescue
            # league needs.
            provision_rescue_league(league, entry.subleague)
        else:
            provision_catalog_league(league, entry)
        created.append(league)
    return created

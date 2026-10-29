"""Create leagues from catalog rows: the one service the league picker and the setup wizard call."""

from django.db.models import Max

from core.league_catalog import CatalogLeague
from core.models import League
from soccer.league_provisioning import provision_catalog_league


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
        league = League.objects.create(
            tournament=tournament,
            name=entry.name,
            abbrev=entry.abbrev,
            order=order,
            league_type=entry.league_type,
            catalog_key=entry.key,
            table_type=entry.table_type,
        )
        provision_catalog_league(league, entry)
        created.append(league)
    return created

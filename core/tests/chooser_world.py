"""The world for ``test_choosers_are_picklists`` (W3-R6): the access-matrix world plus the data
that makes every chooser show up with entity names in it.

``build_world``, ``TOURNAMENT_ROUTES``, ``new_client`` and ``send`` are imported, not copied, and
neither ``test_access_matrix.py`` nor ``test_reachability.py`` is edited.

Added here: four more teams with distinctive names (so a chooser that lists teams is recognised
by its texts), a second referee and field, a volunteer with a login and a role with permissions
(the "Approved volunteers" panel needs a peer row), and a second volunteer role.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from django.db import connection

from core.models import Field, League, Person, Team
from core.tests.access_matrix_helpers import (  # noqa: F401  (re-exported for the test)
    CALLERS,
    TOURNAMENT_ROUTES,
    build_world,
    new_client,
    send,
)
from core.tests.factories import (
    FieldFactory,
    PersonFactory,
    RoleFactory,
    TeamFactory,
    UserFactory,
)
from rescue.tests.factories import RescueFieldFactory
from soccer.models import Referee
from soccer.tests.factories import RefereeFactory
from tests.helpers import give_permission

SOCCER, RESCUE = "soccer", "rescue"


@dataclass
class ChooserWorld:
    base: object  # the access-matrix World
    teams: list = field(default_factory=list)
    names: set = field(default_factory=set)  # strings that identify an entity of the world
    league_texts: list = field(default_factory=list)  # regexes of how a league is written
    pks: dict = field(default_factory=dict)  # model name -> {str(pk)}


def _separate_ids() -> None:
    """Give each model a chooser is recognised by ids from a million range of its own. A list of
    anything else (the roles on the volunteer form) could otherwise hold the same numbers as the
    world's teams, depending on what ran before, and pass for a list of teams."""
    with connection.cursor() as cursor:
        for n, model in enumerate((Team, League, Referee, Person, Field), 1):
            cursor.execute(
                "SELECT setval(seq, greatest(%s, pg_sequence_last_value(seq)))"
                " FROM (SELECT pg_get_serial_sequence(%s, 'id')::regclass AS seq) AS s",
                [n * 1_000_000, model._meta.db_table],
            )


def chooser_world(public: bool = True) -> ChooserWorld:
    _separate_ids()
    world = build_world(public)
    so, rl = world.league[SOCCER], world.league[RESCUE]
    teams = [
        TeamFactory(league=so, name="Zq Team 17"),
        TeamFactory(league=so, name="Zq Team 18"),
        TeamFactory(league=rl, name="Zq Team 19"),
        TeamFactory(league=rl, name="Zq Team 20"),
    ]
    # More than ten teams, so that team keys are two digits (the rule reads keys from 10 up).
    teams += [TeamFactory(league=so, name=f"Zq Team {n}") for n in range(25, 33)]
    RefereeFactory(
        tournament=world.tournament, person__first_name="Zqref", person__last_name="Twentyone"
    )
    FieldFactory(tournament=world.tournament, name="Zq Field 22").leagues.add(so, rl)
    RoleFactory(tournament=world.tournament, name="Zq Role 23")
    arena = RescueFieldFactory(tournament=world.tournament, name="Zq Arena 33")
    for run in world.run.values():  # the Runs page lists the arenas its runs use
        run.field = arena
        run.save(update_fields=["field"])
    # A second approved volunteer with a login: the dashboard's "Approved volunteers" panel
    # lists every holder of a staff role.
    user = UserFactory(email="zq.peer24@example.test")
    PersonFactory(
        tournament=world.tournament,
        user=user,
        first_name="Zqvol",
        last_name="Twentyfour",
        email=user.email,
    )
    give_permission(user, world.tournament, "soccer.committee")

    tid = world.tournament
    models = {
        "Team": Team.objects.filter(league__tournament=tid),
        "League": tid.leagues.all(),
        "Referee": Referee.objects.filter(tournament=tid),
        "Person": Person.objects.filter(tournament=tid),
    }
    models["Field"] = Field.objects.filter(tournament=tid)
    cw = ChooserWorld(base=world, teams=teams)
    for name, qs in models.items():
        cw.pks[name] = {str(obj.pk) for obj in qs}
    for team in models["Team"]:
        cw.names.add(team.name)
    for league in models["League"]:
        cw.pks.setdefault("LeagueAbbrev", set()).add(league.abbrev)
        # A league is written "Name", "AB · Name" or "AB - Name". Matched whole, because "Stage 0
        # (League 0)" is a stage chooser, not a league chooser.
        cw.league_texts.append(
            re.compile(
                rf"^(?:{re.escape(league.abbrev)}\s*[\u00b7\u2014\u2013-]\s*)?{re.escape(league.name)}$"
            )
        )
    # A referee's name is its person's, and every person is listed here.
    for obj in models["Person"]:
        cw.names.update({obj.first_name, obj.last_name})
    for obj in models["Field"]:
        cw.names.add(obj.name)
    cw.names = {n for n in cw.names if n and len(n) >= 5}
    return cw

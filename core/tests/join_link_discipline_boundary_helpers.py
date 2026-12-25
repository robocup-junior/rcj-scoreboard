"""Helpers shared between tests, moved out of ``test_join_link_discipline_boundary``."""

from core.models import JoinLink
from core.models.joining import discipline_label
from core.people.join_links import discipline_roles
from core.tests.factories import (
    LeagueFactory,
    TournamentFactory,
    TournamentMembershipFactory,
    UserFactory,
)


def setup_link(client, discipline, auto_approve):
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament, league_type=discipline)
    host = TournamentMembershipFactory(tournament=tournament).user
    link = JoinLink.create_for(
        tournament,
        created_by=host,
        label=discipline_label(discipline),
        roles=discipline_roles(tournament, discipline),
        auto_approve=auto_approve,
    )
    user = UserFactory(first_name="Ava", last_name="Helper")
    client.force_login(user)
    return tournament, league, host, link, user

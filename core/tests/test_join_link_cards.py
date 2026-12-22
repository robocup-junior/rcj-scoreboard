"""Where the join links show besides their own page: a line on Referees, and the "Invite
people" card on the tournament dashboard."""

import pytest
from django.urls import reverse

from core.models import JoinLink
from core.people.models import Role
from core.people.service import referee_role
from core.tests.factories import LeagueFactory, RoleFactory, UserFactory
from soccer.tests.factories import RefereeFactory
from tests.helpers import switch_off_join_links

pytestmark = pytest.mark.django_db

QR_MARKER = 'class="join-qr-svg"'


class TestRefereePagePointsToJoinLinks:
    """Join links are edited on the People Join links page only; Referees has a line to it."""

    def _html(self, client, tournament):
        url = reverse("tournament:referee_list", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    @pytest.mark.parametrize(
        ("role", "shown"),
        [
            ("host", True),
            ("region_admin", True),
            ("scorer", False),
        ],
    )
    def test_only_hosts_see_the_line(self, client_for, public_tournament, role, shown):
        html = " ".join(self._html(client_for(role), public_tournament).split())
        join_links_url = reverse("tournament:join_links", kwargs={"slug": public_tournament.slug})
        assert (f'<a href="{join_links_url}">People \u203a Join links</a>' in html) is shown

    def test_no_second_editor(self, client_for, tournament, code):
        html = self._html(client_for("host"), tournament)
        assert "People \u203a Join links" in html
        assert QR_MARKER not in html and code not in html
        assert 'value="create"' not in html and 'name="label"' not in html
        assert "data-copy-target" not in html


class TestDashboardInvite:
    """The "Invite people" card: each live join link as a QR code with the link and Copy, shown to
    those who can hand it out while the host shows the links to members."""

    def _html(self, client, tournament):
        url = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
        return client.get(url).content.decode()

    def _volunteer(self, client, tournament, *, sport_role, status="approved"):
        """A volunteer with no staff permission: with a role of a sport (the kind that decides
        applications when the host allows it) or with a general role only."""
        from core.tests.factories import PersonFactory, RoleAssignmentFactory

        user = UserFactory()
        person = PersonFactory(tournament=tournament, user=user, status=status)
        league = LeagueFactory(tournament=tournament, abbrev="VQ") if sport_role else None
        RoleAssignmentFactory(
            person=person, role=RoleFactory(tournament=tournament, league=league, name="Helper")
        )
        client.force_login(user)
        return client

    @pytest.mark.parametrize(
        ("role", "shown"),
        [
            ("host", True),
            ("region_admin", True),
            ("soccer.committee", True),
            ("soccer.inspector", True),
            ("referee", True),
            ("reviewer_row", False),  # reviews Rescue documents: not a Soccer link
            ("viewer", False),
            ("anon", False),
        ],
    )
    def test_who_sees_it(self, client_for, public_tournament, code, role, shown):
        """``code`` is a Soccer referee link: Soccer people see it, Rescue people do not."""
        LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
        html = self._html(client_for(role), public_tournament)
        assert ("Invite people" in html) is shown
        assert (code in html) is shown

    def test_a_pending_sport_volunteer_and_a_pending_referee_see_no_card(
        self, client, public_tournament, code
    ):
        public_tournament.volunteers_may_decide_requests = True
        public_tournament.save()
        self._volunteer(client, public_tournament, sport_role=True, status="applied")
        assert "Invite people" not in self._html(client, public_tournament)
        user = UserFactory()
        RefereeFactory(tournament=public_tournament, person__user=user, person__status="applied")
        client.force_login(user)
        assert "Invite people" not in self._html(client, public_tournament)

    def test_a_deciding_volunteer_sees_only_their_sports_general_and_bare_links(
        self, client, public_tournament
    ):
        """The volunteer holds a role of Soccer (their league ``VQ``): they see the Soccer link,
        a link of no sport and a link without roles, never the Rescue link or the mixed one."""
        self._volunteer(client, public_tournament, sport_role=True)
        vq = public_tournament.leagues.get(abbrev="VQ")
        LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
        soccer = RoleFactory(tournament=public_tournament, league=vq, name="Mine")
        rescue = Role.objects.create(tournament=public_tournament, name="Maze", sport="rescue")
        general = Role.objects.create(tournament=public_tournament, name="Desk")
        links = {
            "soccer": JoinLink.create_for(public_tournament, label="Mine", roles=[soccer]),
            "rescue": JoinLink.create_for(public_tournament, label="Other", roles=[rescue]),
            "general": JoinLink.create_for(public_tournament, label="Desk", roles=[general]),
            "bare": JoinLink.create_for(public_tournament, label="Bare"),
            "mixed": JoinLink.create_for(public_tournament, label="Both", roles=[soccer, rescue]),
        }
        public_tournament.volunteers_may_decide_requests = False
        public_tournament.save()
        assert "Invite people" not in self._html(client, public_tournament)
        public_tournament.volunteers_may_decide_requests = True
        public_tournament.save()
        html = self._html(client, public_tournament)
        assert {name for name, link in links.items() if link.code in html} == {
            "soccer",
            "general",
            "bare",
        }

    def test_a_plain_volunteer_never_sees_it(self, client, public_tournament, code):
        public_tournament.volunteers_may_decide_requests = True
        public_tournament.save()
        self._volunteer(client, public_tournament, sport_role=False)
        html = self._html(client, public_tournament)
        assert "Invite people" not in html and code not in html

    def test_members_see_only_the_links_of_their_own_sports(self, client_for, public_tournament):
        """Organizers see every link. The rest see the links whose roles all belong to their
        sports, and links with no sport; a link mixing sports needs every one of them."""
        LeagueFactory(tournament=public_tournament, abbrev="RQ", league_type="rescue")
        soccer = referee_role(public_tournament)
        rescue = Role.objects.create(tournament=public_tournament, name="Maze", sport="rescue")
        general = Role.objects.create(tournament=public_tournament, name="Desk")
        links = {
            "soccer": JoinLink.create_for(public_tournament, label="Soccer", roles=[soccer]),
            "rescue": JoinLink.create_for(public_tournament, label="Rescue", roles=[rescue]),
            "general": JoinLink.create_for(public_tournament, label="General", roles=[general]),
            "bare": JoinLink.create_for(public_tournament, label="Bare"),
            "soccer+general": JoinLink.create_for(
                public_tournament, label="SoccerPlus", roles=[soccer, general]
            ),
            "mixed": JoinLink.create_for(public_tournament, label="Mixed", roles=[soccer, rescue]),
        }

        def seen(role):
            html = self._html(client_for(role), public_tournament)
            return {name for name, link in links.items() if link.code in html}

        assert seen("host") == set(links)
        assert seen("referee") == {"soccer", "general", "bare", "soccer+general"}
        assert seen("soccer.committee") == {"soccer", "general", "bare", "soccer+general"}
        assert seen("reviewer_row") == {"rescue", "general", "bare"}
        # The results desk holds Soccer and Rescue: the mixed link too.
        assert seen("scorer") == set(links)
        # Nothing but sport-free links: a Rescue committee does not see the Soccer referee link.
        assert seen("rescue.committee") == {"rescue", "general", "bare"}

    def test_it_is_one_block_per_live_link_with_qr_link_and_copy_and_nothing_else(
        self, client_for, public_tournament, code
    ):
        second = JoinLink.create_for(public_tournament, label="Helpers")
        gone = JoinLink.create_for(public_tournament, label="Switched off")
        gone.active = False
        gone.save()
        html = self._html(client_for("host"), public_tournament)
        card = html.split('id="invite"', 1)[1].split("</details>", 1)[0]
        assert card.count(QR_MARKER) == 2  # the fixture's link and Helpers
        assert "Helpers" in card and "Switched off" not in card
        assert second.code in card and code in card  # the link is in the field below its QR
        assert card.count(" hidden>Copy</button>") == 2  # the script shows Copy
        assert html.count("js/copy_link.js") == 1
        # nothing but the links: no code line, roles or settings
        assert "Or enter the code" not in card and "Roles" not in card

    def test_hidden(self, client_for, tournament, code):
        referee = client_for("referee")
        tournament.show_join_link_to_members = False
        tournament.save()
        hidden = {"setting_off": self._html(referee, tournament)}
        hidden["setting_off_host"] = self._html(client_for("host"), tournament)
        tournament.show_join_link_to_members = True
        tournament.is_archived = True
        tournament.save()
        hidden["archived"] = self._html(referee, tournament)
        tournament.is_archived = False
        tournament.save()
        switch_off_join_links(tournament)
        hidden["joining_off"] = self._html(referee, tournament)
        for state, html in hidden.items():
            assert "Invite people" not in html, state
            assert QR_MARKER not in html, state

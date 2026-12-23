"""Comments on an application (``core.people.comments``): who writes, who reads, who is told."""

import pytest
from django.core.exceptions import PermissionDenied
from django.test import Client
from django.urls import reverse

from core.mail.models import OutboundEmail
from core.mail.volunteer_texts import Purpose
from core.people.approval_models import ApprovalMode, PersonComment, Side
from core.people.approvers import viewer_rights
from core.people.comments import add_comment, comment_choices, visible_comments
from core.scopes import staff_snapshot
from core.tests.factories import group_member, make_applicant
from tests.helpers import make_caller

SHARED = PersonComment.Visibility.SHARED.value
LOCAL, INTL = Side.LOCAL.value, Side.INTERNATIONAL.value


def _viewer(user, applicant):
    tournament = applicant.tournament
    return viewer_rights(user, tournament, staff_snapshot(user, tournament), applicant)


def _comment(applicant, author, body, visibility=SHARED):
    return add_comment(
        applicant, author, staff_snapshot(author, applicant.tournament), body, visibility
    )


def _read(applicant, user):
    return list(visible_comments(applicant, _viewer(user, applicant)))


def _told(tournament, user):
    rows = OutboundEmail.objects.filter(tournament=tournament, to_email=user.email)
    return [row for row in rows if Purpose.NEW_COMMENT in row.types]


def _url(applicant):
    return reverse(
        "tournament:application_comment",
        kwargs={"slug": applicant.tournament.slug, "pk": applicant.pk},
    )


@pytest.fixture
def international(tournament):
    tournament.approval_mode = ApprovalMode.INTERNATIONAL
    tournament.save(update_fields=["approval_mode"])
    return tournament


@pytest.mark.django_db
class TestRegularMode:
    @pytest.mark.sweep
    def test_a_posted_comment_is_read_by_every_approver(self, tournament, host, host_client):
        applicant = make_applicant(tournament=tournament)
        committee = make_caller("soccer.committee", tournament)
        host_client.post(_url(applicant), {"body": "Knows the rules well", "visibility": SHARED})
        comment = PersonComment.objects.get()
        assert (comment.person, comment.author, comment.body) == (
            applicant,
            host,
            "Knows the rules well",
        )
        assert _read(applicant, committee) == [comment]
        assert _read(applicant, make_caller("rescue.committee", tournament)) == []

    def test_there_are_no_side_comments(self, tournament, host):
        applicant = make_applicant(tournament=tournament)
        assert comment_choices(_viewer(host, applicant), tournament) == [(SHARED, "All approvers")]
        with pytest.raises(PermissionDenied, match="shared with all"):
            _comment(applicant, host, "For us only", LOCAL)
        assert not PersonComment.objects.exists()

    def test_a_peer_neither_reads_nor_writes_comments(self, tournament, host):
        tournament.volunteers_may_decide_requests = True
        tournament.save(update_fields=["volunteers_may_decide_requests"])
        applicant = make_applicant(tournament=tournament)
        peer = make_caller("soccer.inspector", tournament)
        _comment(applicant, host, "Among approvers")
        assert _read(applicant, peer) == []
        client = Client()
        client.force_login(peer)
        client.post(_url(applicant), {"body": "Me too", "visibility": SHARED})
        assert [c.body for c in PersonComment.objects.all()] == ["Among approvers"]

    def test_the_applicant_cannot_comment_on_their_own_application(self, tournament, host):
        applicant = make_applicant(tournament=tournament)
        with pytest.raises(PermissionDenied, match="Only the approvers"):
            _comment(applicant, applicant.user, "Pick me")


@pytest.mark.django_db
class TestInternationalMode:
    @pytest.mark.sweep
    def test_a_side_comment_is_read_by_that_side_and_by_the_organizers(self, international, host):
        applicant = make_applicant(tournament=international)
        committee = make_caller("soccer.committee", international)
        local_member = group_member(international, LOCAL)
        abroad = _comment(applicant, committee, "Seen at the last world cup", INTL)
        ours = _comment(applicant, local_member, "Lives nearby", LOCAL)
        shared = _comment(applicant, host, "Fine by us")
        assert _read(applicant, committee) == [abroad, shared]
        assert _read(applicant, local_member) == [ours, shared]
        assert _read(applicant, host) == [abroad, ours, shared]  # an organizer reads every one

    def test_nobody_writes_for_a_side_they_do_not_approve(self, international, host):
        applicant = make_applicant(tournament=international)
        committee = make_caller("soccer.committee", international)
        choices = [
            value for value, _ in comment_choices(_viewer(committee, applicant), international)
        ]
        assert choices == [SHARED, INTL]
        with pytest.raises(PermissionDenied, match="that side"):
            _comment(applicant, committee, "Not mine to write", LOCAL)

    def test_earlier_commenters_who_may_read_a_comment_are_told(self, international, host):
        applicant = make_applicant(tournament=international)
        committee = make_caller("soccer.committee", international)
        local_member = group_member(international, LOCAL)
        _comment(applicant, host, "First")
        assert _told(international, host) == []  # nobody is told of their own comment

        _comment(applicant, committee, "Second")
        assert len(_told(international, host)) == 1

        _comment(applicant, local_member, "Local only", LOCAL)
        assert len(_told(international, host)) == 2
        assert _told(international, committee) == []  # cannot read it, so is not told
        assert _told(international, local_member) == []

    def test_an_approval_group_member_comments_from_the_dashboard(self, international, host):
        # Volunteer applications and the person's page are not theirs to open.
        applicant = make_applicant(tournament=international)
        member = group_member(international, LOCAL)
        _comment(applicant, host, "Ask about Saturday")
        client = Client()
        client.force_login(member)
        dashboard = reverse("tournament:dashboard", kwargs={"slug": international.slug})
        page = client.get(dashboard).content.decode()
        assert "Ask about Saturday" in page
        assert f'action="{_url(applicant)}"' in page

        response = client.post(
            _url(applicant), {"body": "Free all day", "visibility": LOCAL, "next": dashboard}
        )
        assert response.url == dashboard
        assert [c.body for c in _read(applicant, host)] == ["Ask about Saturday", "Free all day"]

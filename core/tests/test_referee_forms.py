import datetime
import zoneinfo
from decimal import Decimal

import pytest
from django.contrib.auth import get_user_model

from core.forms.referee import RefereeForm
from core.tests.factories import LeagueFactory, TournamentFactory, UserFactory
from soccer.tests.factories import RefereeFactory, RefereeLeagueEligibilityFactory

pytestmark = pytest.mark.django_db

User = get_user_model()


def _data(**overrides):
    return {"first_name": "Ada", "last_name": "Lovelace", "active": True, **overrides}


def _eligible(referee):
    return set(referee.league_eligibilities.values_list("league_id", flat=True))


@pytest.fixture
def tour():
    return TournamentFactory(timezone="Europe/Bratislava")


@pytest.fixture
def referee(tour):
    return RefereeFactory(tournament=tour)


def _local(tour, day, hour, minute=0):
    return datetime.datetime.combine(
        day, datetime.time(hour, minute), tzinfo=zoneinfo.ZoneInfo(tour.timezone)
    )


def test_referee_form_pins_tournament_and_scopes_leagues(tour):
    in_league = LeagueFactory(tournament=tour, abbrev="IR")
    other = LeagueFactory()
    form = RefereeForm(data=_data(), tournament=tour)
    pks = set(form.fields["leagues"].queryset.values_list("pk", flat=True))
    assert in_league.pk in pks
    assert other.pk not in pks
    assert form.is_valid(), form.errors
    assert form.save().tournament_id == tour.pk


def test_sync_eligibility_adds_removes_and_is_idempotent(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis)
    assert list(RefereeForm(instance=referee, tournament=tour).fields["leagues"].initial) in (
        [ir.pk, vis.pk],
        [vis.pk, ir.pk],
    )
    form = RefereeForm(data=_data(leagues=[ir.pk, ev3.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    form.sync_eligibility(referee)
    assert _eligible(referee) == {ir.pk, ev3.pk}
    assert referee.league_eligibilities.count() == 2


def test_blank_email_leaves_user_null(tour):
    form = RefereeForm(data=_data(), tournament=tour)
    assert form.is_valid(), form.errors
    assert form.save().person.user_id is None


def test_new_email_is_stored_on_the_person_and_creates_no_account(tour):
    users_before = User.objects.count()
    form = RefereeForm(data=_data(email="Ref@Example.com"), tournament=tour)
    assert form.is_valid(), form.errors
    person = form.save().person
    assert (person.email, person.first_name, person.status) == (
        "ref@example.com",
        "Ada",
        "approved",
    )
    assert person.user_id is None
    assert User.objects.count() == users_before


def test_first_login_links_the_referee(tour, client):
    from django.core import mail
    from sesame.utils import get_query_string

    referee = RefereeForm(data=_data(email="Ref@Example.com"), tournament=tour)
    assert referee.is_valid(), referee.errors
    referee = referee.save()
    other = RefereeFactory(tournament=tour)
    client.post("/accounts/login/", {"email": "ref@example.com"})
    assert len(mail.outbox) == 1
    user = User.objects.get(email="ref@example.com")
    referee.person.refresh_from_db()
    assert referee.person.user_id is None  # requesting the link proves nothing yet
    challenge = client.session["login_challenge"]
    response = client.get(f"/accounts/login/verify/{get_query_string(user)}&challenge={challenge}")
    assert response.status_code == 302
    referee.person.refresh_from_db()
    other.person.refresh_from_db()
    assert referee.person.user_id == user.pk
    assert other.person.user_id is None


def test_changing_the_email_before_login_links_the_new_address(tour, client):
    from sesame.utils import get_query_string

    referee = RefereeFactory(tournament=tour, person__email="typo@example.com")
    form = RefereeForm(data=_data(email="right@example.com"), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors
    form.save()
    assert RefereeForm(tournament=tour, instance=referee).fields["email"].initial == (
        "right@example.com"
    )
    client.post("/accounts/login/", {"email": "typo@example.com"})
    typo = User.objects.get(email="typo@example.com")
    client.get(
        f"/accounts/login/verify/{get_query_string(typo)}"
        f"&challenge={client.session['login_challenge']}"
    )
    referee.person.refresh_from_db()
    assert referee.person.user_id is None
    client.post("/accounts/logout/")
    client.post("/accounts/login/", {"email": "right@example.com"})
    right = User.objects.get(email="right@example.com")
    client.get(
        f"/accounts/login/verify/{get_query_string(right)}"
        f"&challenge={client.session['login_challenge']}"
    )
    referee.person.refresh_from_db()
    assert referee.person.user_id == right.pk


def test_login_does_not_link_a_second_person_of_the_same_tournament(tour):
    from core.people.service import link_people

    user = UserFactory(email="ref@example.com")
    first = RefereeFactory(tournament=tour, person__user=user)
    second = RefereeFactory(tournament=tour, person__email="REF@example.com")
    assert link_people(user) == []
    second.person.refresh_from_db()
    assert second.person.user_id is None
    first.person.refresh_from_db()
    assert first.person.user_id == user.pk


def test_changing_the_email_moves_the_account_and_its_reviewer_rows(tour):
    """The person keeps their roles; the account follows the new e-mail, and the reviewer rows
    of the old account go to the new one."""
    from core.people.service import give_role, permission_role
    from documents.models import Reviewer

    league = LeagueFactory(tournament=tour, league_type="soccer")
    old = UserFactory(email="old@example.com")
    new = UserFactory(email="new@example.com")
    referee = RefereeFactory(tournament=tour, person__user=old, person__email="old@example.com")
    role = permission_role(tour, "soccer.reviewer")
    give_role(referee.person, role)
    assert Reviewer.objects.filter(user=old, league=league).exists()

    form = RefereeForm(data=_data(email="new@example.com"), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors
    person = form.save().person

    assert (person.email, person.user_id) == ("new@example.com", new.pk)
    assert person.assignments.filter(role=role).exists()
    assert list(Reviewer.objects.values_list("user_id", "league_id")) == [(new.pk, league.pk)]


def test_changing_the_email_to_one_without_an_account_drops_reviewer_rows_only_when_confirmed(
    tour,
):
    from core.people.service import give_role, permission_role
    from documents.models import Reviewer

    LeagueFactory(tournament=tour, league_type="soccer")
    old = UserFactory(email="old@example.com")
    referee = RefereeFactory(
        tournament=tour,
        person__user=old,
        person__email="old@example.com",
        person__first_name="Ada",
        person__last_name="Lovelace",
    )
    role = permission_role(tour, "soccer.reviewer")
    give_role(referee.person, role)

    form = RefereeForm(data=_data(email="fresh@example.com"), tournament=tour, instance=referee)
    assert not form.is_valid()
    assert form.errors["confirm_reviews"] == [
        "This drops Ada Lovelace's document review assignments. Tick the box to save anyway, "
        "or keep the e-mail."
    ]
    assert Reviewer.objects.filter(user=old).exists()

    form = RefereeForm(
        data=_data(email="fresh@example.com", confirm_reviews="on"),
        tournament=tour,
        instance=referee,
    )
    assert form.is_valid(), form.errors
    person = form.save().person

    assert (person.email, person.user_id) == ("fresh@example.com", None)
    assert person.assignments.filter(role=role).exists()
    assert not Reviewer.objects.exists()


def _reviewing(tour, user, league):
    """``user`` holds a reviewer row of ``league``, an assignment there and one submitted review
    that counts. Returns the assignment."""
    from django.utils import timezone

    from core.tests.factories import TeamFactory
    from documents.models import Reviewer
    from documents.tests.factories import (
        DocumentFactory,
        ReviewBlockFactory,
        ReviewFactory,
        SubmissionFactory,
        assign_reviewer,
    )

    document = DocumentFactory(league=league, name="TDP")
    block = ReviewBlockFactory(document=document)
    assignment = assign_reviewer(block, Reviewer.objects.get(user=user, league=league))
    submission = SubmissionFactory(
        team=TeamFactory(league=league), document=document, submitted_at=timezone.now()
    )
    ReviewFactory(submission=submission, reviewer=user, submitted_at=timezone.now())
    return assignment


def test_clearing_the_email_of_a_reviewer_counts_the_reviews_it_drops(tour):
    from core.people.service import give_role, permission_role

    league = LeagueFactory(tournament=tour, league_type="soccer")
    old = UserFactory(email="old@example.com")
    referee = RefereeFactory(
        tournament=tour,
        person__user=old,
        person__first_name="Ada",
        person__last_name="Lovelace",
    )
    give_role(referee.person, permission_role(tour, "soccer.reviewer"))
    _reviewing(tour, old, league)

    form = RefereeForm(data=_data(email=""), tournament=tour, instance=referee)
    assert not form.is_valid()
    assert form.errors["confirm_reviews"] == [
        "This drops Ada Lovelace's document review assignments; 1 submitted review will no "
        "longer count. Tick the box to save anyway, or keep the e-mail."
    ]


def test_moving_to_another_account_keeps_the_assignments_and_the_reviews(tour):
    """Ruling AL: the reviewer rows are re-pointed, so the assignments stay, and the old
    account's reviews go along and keep counting."""
    from core.people.service import give_role, permission_role
    from documents.coverage import counting_reviews
    from documents.models import Review, ReviewAssignment

    league = LeagueFactory(tournament=tour, league_type="soccer")
    old = UserFactory(email="old@example.com")
    new = UserFactory(email="new@example.com")
    referee = RefereeFactory(tournament=tour, person__user=old)
    give_role(referee.person, permission_role(tour, "soccer.reviewer"))
    assignment = _reviewing(tour, old, league)

    form = RefereeForm(data=_data(email="new@example.com"), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors
    form.save()

    assert ReviewAssignment.objects.get(pk=assignment.pk).reviewer.user_id == new.pk
    assert list(Review.objects.values_list("reviewer_id", flat=True)) == [new.pk]
    assert counting_reviews(new, tour, "soccer") == 1


def test_moving_to_an_account_that_reviews_there_already_merges_the_assignments(tour):
    from core.people.service import give_role, permission_role, set_account
    from documents.models import ReviewAssignment, Reviewer
    from documents.tests.factories import ReviewerFactory

    league = LeagueFactory(tournament=tour, league_type="soccer")
    old = UserFactory(email="old@example.com")
    new = UserFactory(email="new@example.com")
    referee = RefereeFactory(tournament=tour, person__user=old)
    give_role(referee.person, permission_role(tour, "soccer.reviewer"))
    assignment = _reviewing(tour, old, league)
    held = ReviewerFactory(user=new, league=league)

    set_account(referee.person, new)

    assert list(Reviewer.objects.values_list("pk", flat=True)) == [held.pk]
    assert ReviewAssignment.objects.get(pk=assignment.pk).reviewer_id == held.pk


def test_the_person_notes_are_the_organizers(tour):
    """I3: a referee manager who is no organizer neither sees nor overwrites them."""
    from core.tests.factories import PersonFactory
    from tests.helpers import make_caller

    chair = make_caller("soccer.committee", tour)
    host = make_caller("host", tour)
    referee = RefereeFactory(tournament=tour, person__notes="Organizers only")

    assert "notes" in RefereeForm(tournament=tour, instance=referee, recorded_by=host).fields
    form = RefereeForm(tournament=tour, instance=referee, recorded_by=chair)
    assert "notes" not in form.fields
    form = RefereeForm(
        data=_data(notes="Overwritten"), tournament=tour, instance=referee, recorded_by=chair
    )
    assert form.is_valid(), form.errors
    form.save()
    referee.person.refresh_from_db()
    assert referee.person.notes == "Organizers only"

    # A new referee joining a person keeps the person's notes too.
    PersonFactory(tournament=tour, email="vol@example.com", notes="Speaks French")
    form = RefereeForm(
        data=_data(email="vol@example.com", notes="Whistle"), tournament=tour, recorded_by=chair
    )
    assert form.is_valid(), form.errors
    assert form.save().person.notes == "Speaks French"


def test_a_new_referee_joins_the_person_with_that_email(tour):
    from core.tests.factories import PersonFactory

    person = PersonFactory(tournament=tour, email="vol@example.com", notes="Speaks French")
    form = RefereeForm(data=_data(email="VOL@example.com", notes="Whistle"), tournament=tour)
    assert form.is_valid(), form.errors
    referee = form.save()
    assert referee.person_id == person.pk
    person.refresh_from_db()
    assert (person.first_name, person.notes) == ("Ada", "Speaks French\n\nWhistle")


def test_an_already_linked_referee_stays_linked_when_the_form_is_saved_unchanged(tour):
    user = UserFactory(email="ref@example.com")
    referee = RefereeFactory(tournament=tour, person__user=user)
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour, instance=referee)
    assert form.is_valid(), form.errors
    assert form.save().person.user_id == user.pk


def test_existing_email_links_without_duplicate_user(tour):
    existing = UserFactory(email="ref@example.com")
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour)
    assert form.is_valid(), form.errors
    assert form.save().person.user_id == existing.pk
    assert User.objects.filter(email__iexact="ref@example.com").count() == 1


def test_edit_prefills_email_and_clearing_it_unlinks():
    ref = RefereeFactory(person__user=UserFactory(email="ref@example.com"))
    assert RefereeForm(tournament=ref.tournament, instance=ref).fields["email"].initial == (
        "ref@example.com"
    )
    form = RefereeForm(data=_data(email=""), tournament=ref.tournament, instance=ref)
    assert form.is_valid(), form.errors
    assert form.save().person.user_id is None


def test_email_already_linked_in_same_tournament_is_rejected(tour):
    RefereeFactory(tournament=tour, person__user=UserFactory(email="ref@example.com"))
    form = RefereeForm(data=_data(email="ref@example.com"), tournament=tour)
    assert not form.is_valid()
    assert "email" in form.errors


def test_login_email_shared_in_same_tournament_is_rejected_case_insensitively(tour):
    RefereeFactory(
        tournament=tour,
        person__first_name="Grace",
        person__last_name="Hopper",
        person__email="ref@example.com",
    )
    form = RefereeForm(data=_data(email="REF@Example.com"), tournament=tour)
    assert not form.is_valid()
    assert "Grace Hopper" in form.errors["email"][0]


def test_login_email_may_repeat_across_tournaments_and_on_the_same_referee(tour):
    RefereeFactory(tournament=TournamentFactory(), person__email="ref@example.com")
    assert RefereeForm(data=_data(email="ref@example.com"), tournament=tour).is_valid()
    own = RefereeFactory(tournament=tour, person__email="own@example.com")
    assert RefereeForm(
        data=_data(email="own@example.com"), tournament=tour, instance=own
    ).is_valid()


def test_db_rejects_duplicate_login_email_in_a_tournament(tour):
    from django.db import IntegrityError, transaction

    RefereeFactory(tournament=tour, person__email="ref@example.com")
    with pytest.raises(IntegrityError), transaction.atomic():
        RefereeFactory(tournament=tour, person__email="REF@example.com")
    RefereeFactory(tournament=tour, person__email="")
    RefereeFactory(tournament=tour, person__email="")


def test_the_referee_form_asks_for_no_time(tour):
    """RF-01: availability is painted on the referee calendar, not typed here."""
    for form in (RefereeForm(tournament=tour), RefereeForm(tournament=tour, data=_data())):
        assert not {f for f in form.fields if "availab" in f}
    assert "position" not in form.fields
    assert "or more counts as experienced" in form.fields["experience_level"].help_text
    assert form.is_valid(), form.errors
    assert not form.save().availability.exists()


# --- experience level and past events (#382) ------------------------------------------------


@pytest.mark.parametrize("value", ["0", "2.5", "3.0", "5", "5.0"])
def test_experience_level_accepts_decimals_from_0_to_5(tour, value):
    form = RefereeForm(data=_data(experience_level=value), tournament=tour)
    assert form.is_valid(), form.errors


@pytest.mark.parametrize("value", ["5.1", "-1", "2.55", "abc"])
def test_experience_level_rejects_values_outside_the_scale(tour, value):
    form = RefereeForm(data=_data(experience_level=value), tournament=tour)
    assert not form.is_valid()
    assert "experience_level" in form.errors


def test_experience_and_past_events_are_saved_and_optional(tour):
    form = RefereeForm(data=_data(experience_level="2.5", past_events="4"), tournament=tour)
    assert form.is_valid(), form.errors
    saved = form.save()
    saved.refresh_from_db()
    assert (saved.experience_level, saved.past_events) == (Decimal("2.5"), 4)
    blank = RefereeForm(data=_data(first_name="Bo"), tournament=tour)
    assert blank.is_valid(), blank.errors
    assert blank.save().experience_level is None


def test_negative_past_events_are_rejected(tour):
    form = RefereeForm(data=_data(past_events="-1"), tournament=tour)
    assert not form.is_valid()


@pytest.mark.parametrize(
    ("level", "experienced"), [("3.0", True), ("2.9", False), ("5.0", True), (None, False)]
)
def test_three_or_more_counts_as_experienced(level, experienced):
    referee = RefereeFactory.build(experience_level=None if level is None else Decimal(level))
    assert referee.is_experienced is experienced


# --- R32: "can referee" versus "wants to referee" ---------------------------------------------


def _wants(referee):
    return dict(referee.league_eligibilities.values_list("league__abbrev", "wants"))


def test_the_form_saves_can_and_want_per_league(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    ev3 = LeagueFactory(tournament=tour, abbrev="EV3")
    form = RefereeForm(
        data=_data(leagues=[ir.pk, vis.pk], wanted_leagues=[vis.pk, ev3.pk]),
        instance=referee,
        tournament=tour,
    )
    assert form.is_valid(), form.errors
    form.save()
    form.sync_eligibility(referee)
    # Wanting EV3 also makes them able to referee it.
    assert _wants(referee) == {"IR": False, "VIS": True, "EV3": True}


def test_editing_changes_wants_without_recreating_rows(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    row = RefereeLeagueEligibilityFactory(referee=referee, league=ir)  # a pre-split row: both
    assert row.wants is True
    form = RefereeForm(data=_data(leagues=[ir.pk]), instance=referee, tournament=tour)
    assert form.is_valid(), form.errors
    form.sync_eligibility(referee)
    row.refresh_from_db()
    assert row.wants is False


def test_the_form_prefills_wanted_leagues_from_the_wants_flag(tour, referee):
    ir = LeagueFactory(tournament=tour, abbrev="IR")
    vis = LeagueFactory(tournament=tour, abbrev="VIS")
    RefereeLeagueEligibilityFactory(referee=referee, league=ir, wants=True)
    RefereeLeagueEligibilityFactory(referee=referee, league=vis, wants=False)
    form = RefereeForm(instance=referee, tournament=tour)
    assert list(form.fields["wanted_leagues"].initial) == [ir.pk]
    assert set(form.fields["leagues"].initial) == {ir.pk, vis.pk}

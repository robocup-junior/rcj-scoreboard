"""The Soccer referee role, the referee card of the volunteer application (#588) and what an
approval carries from it to the referee record."""

import datetime
import zoneinfo
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.people.applications import role_wish
from core.people.models import Person
from core.people.referee_answers import NOTE_HEADING
from core.people.service import ensure_referee, permission_role, referee_role
from core.people.updates import referee_rows, referee_updated_ids, shown_state
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    TeamFactory,
    past_entry,
)
from core.tests.person_page_helpers import person_page_data, person_url
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from soccer.models import Referee
from soccer.models.referee import EXPERIENCED_LEVEL, VERY_EXPERIENCED_LEVEL
from soccer.referees.experience import fill_level_if_blank, suggested_level
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    StageFactory,
)
from tests.helpers import make_caller

pytestmark = pytest.mark.django_db


@pytest.fixture
def setup(public_tournament):
    """A soccer tournament: two leagues with teams, and the Referee role."""
    se = LeagueFactory(tournament=public_tournament, league_type="soccer", abbrev="SE")
    sl = LeagueFactory(tournament=public_tournament, league_type="soccer", abbrev="SL")
    LeagueFactory(tournament=public_tournament, league_type="rescue", abbrev="RL")
    alpha = TeamFactory(league=se, name="Alpha", organizations=["Gymnasium Nord"])
    beta = TeamFactory(league=sl, name="Beta")
    return {"se": se, "sl": sl, "alpha": alpha, "beta": beta}


# -- the card on the form ----------------------------------------------------------------


def test_the_referee_record_keeps_what_staff_entered_and_gets_a_level(
    host_client, public_tournament, setup
):
    # A referee set up by a host keeps what the host entered; the answers add no league either.
    person = PersonFactory(
        tournament=public_tournament,
        referee_answers={"organizations": ["Answered"], "can": [setup["se"].pk], "want": []},
    )
    referee = RefereeFactory(
        tournament=public_tournament, person=person, organizations=["Host entered"]
    )
    ensure_referee(person)
    referee.refresh_from_db()
    assert referee.organizations == ["Host entered"]
    assert not referee.league_eligibilities.exists()

    # A long conflict note never pushes the notes past their limit.
    limit = Person._meta.get_field("notes").max_length
    noted = PersonFactory(
        tournament=public_tournament,
        notes="x" * (limit - 120),
        referee_answers={"conflict_note": "family " * 70, "can": [], "want": []},
    )
    ensure_referee(noted)
    noted.refresh_from_db()
    assert len(noted.notes) <= limit and NOTE_HEADING in noted.notes
    noted.full_clean()  # the person form can still save it
    # No room left: nothing is appended, and the full text stays in the answers.
    full = PersonFactory(
        tournament=public_tournament,
        notes="y" * limit,
        referee_answers={"conflict_note": "family"},
    )
    ensure_referee(full)
    full.refresh_from_db()
    assert full.notes == "y" * limit and full.referee_answers["conflict_note"] == "family"

    # The experience level is suggested from the ticked past tournaments.
    steps = {0: None, 1: "1.0", 2: "2.0", 3: "3.0", 4: "3.0", 5: "4.0", 8: "5.0", 12: "5.0"}
    for ticked, level in steps.items():
        assert suggested_level(ticked) == (Decimal(level) if level else None), ticked
    assert suggested_level(3) >= EXPERIENCED_LEVEL and suggested_level(2) < EXPERIENCED_LEVEL
    assert suggested_level(5) >= VERY_EXPERIENCED_LEVEL > suggested_level(4)

    # A new referee gets it, and a level staff set is never replaced.
    leveled = PersonFactory(tournament=public_tournament)
    _worked_at(leveled, 3)
    referee = ensure_referee(leveled)
    assert referee.experience_level == Decimal("3.0")
    referee.experience_level = Decimal("1.5")
    referee.save(update_fields=["experience_level"])
    _worked_at(leveled, 8)
    ensure_referee(leveled)
    referee.refresh_from_db()
    assert referee.experience_level == Decimal("1.5")

    # A referee without a level follows later ticks, and the person's page prefills it.
    blank = RefereeFactory(tournament=public_tournament)
    assert fill_level_if_blank(blank) is False  # nothing ticked: not assessed
    _worked_at(blank.person, 5)
    assert fill_level_if_blank(blank) is True
    assert blank.experience_level == Decimal("4.0")
    other = RefereeFactory(tournament=public_tournament)
    _worked_at(other.person, 3)
    assert Referee.objects.get(pk=other.pk).experience_level is None
    url = reverse(
        "tournament:person_edit",
        kwargs={"slug": public_tournament.slug, "pk": other.person_id},
    )
    form = host_client.get(url).context["referee_form"]
    assert form.initial["experience_level"] == Decimal("3.0")
    assert "Prefilled with 3.0" in form.fields["experience_level"].help_text


def _worked_at(person, n):
    """They helped at ``n`` past tournaments, and took part in one more, which does not count."""
    person.past_tournaments = [
        past_entry(f"RoboCup {2000 + i}", 2000 + i, "organizer" if i % 2 else "volunteer")
        for i in range(n)
    ] + [past_entry("RoboCup 1999", 1999, "participant")]
    person.save()


# -- a new application of an approved referee ------------------------------------------------


@pytest.fixture
def reapplied(public_tournament, setup):
    """An approved referee limited to the SE league and assigned to a match of Alpha, whose
    application now names a second league (SL), Alpha as a conflict, an organization and a
    note."""
    answers = {
        "can": [setup["se"].pk, setup["sl"].pk],
        "want": [setup["sl"].pk],
        "organizations": ["Robo Club"],
        "conflict_teams": [setup["alpha"].pk],
        "conflict_note": "My cousin plays for Alpha",
    }
    referee = RefereeFactory(
        tournament=public_tournament,
        person__status=Person.Status.APPROVED,
        person__applied_at=datetime.datetime(2026, 1, 1, tzinfo=datetime.UTC),
        person__referee_answers=answers,
        # What the committee saw when it made them a referee of SE.
        person__referee_answers_decided={"can": [setup["se"].pk]},
    )
    RefereeLeagueEligibilityFactory(referee=referee, league=setup["se"])
    tz = zoneinfo.ZoneInfo(public_tournament.timezone)
    match = MatchFactory(
        stage=StageFactory(league=setup["se"]),
        home_team=setup["alpha"],
        scheduled_start=datetime.datetime.combine(
            public_tournament.start_date, datetime.time(10), tzinfo=tz
        ),
        duration=datetime.timedelta(minutes=25),
    )
    MatchRefereeFactory(match=match, referee=referee)
    return referee, match


def referee_state(referee) -> dict:
    """Everything an application could change about a referee, for one readable comparison."""
    referee.refresh_from_db()
    referee.person.refresh_from_db()
    return {
        "active": referee.active,
        "leagues": sorted(referee.league_eligibilities.values_list("league_id", "wants")),
        "organizations": referee.organizations,
        "regions": referee.regions,
        "conflicts": sorted(referee.conflicts.values_list("team_id", "reason")),
        "assignments": sorted(referee.match_assignments.values_list("match_id", flat=True)),
        "person notes": referee.person.notes,
    }


def post_person_page(client, tournament, person, card=None, **fields):
    """Save the person's page as the page just opened posts it. The page's ``shown_*`` tokens
    are what it shows now (``shown_state``): deriving them saves the render of the page; the
    page's own tokens are tested in test_person_updates."""
    person.refresh_from_db()
    shown = {f"shown_{part}": token for part, token in shown_state(person).items()}
    data = {**shown, **person_page_data(person, card, **fields)}
    return client.post(person_url(tournament, person), data)


def _rows(referee):
    referee.refresh_from_db()  # and with it the person, as the pages saved it
    return {row.key: row for row in referee_rows(referee)}


def _unsettle(referee, setup):
    """Back to the state of ``reapplied``: the answers differ from the last decision."""
    person = referee.person
    person.referee_answers_decided = {"can": [setup["se"].pk]}
    person.wishes_changed_at = None
    person.save(update_fields=["referee_answers_decided", "wishes_changed_at"])
    referee.league_eligibilities.exclude(league=setup["se"]).delete()
    referee.organizations = []
    referee.save(update_fields=["organizations"])
    assert set(_rows(referee)) == {"leagues", "organizations", "conflict_teams", "conflict_note"}


def test_saving_the_persons_page_settles_the_updated_rows(
    host_client, client_for, public_tournament, setup, reapplied
):
    """Each save of the person's page is the decision: "Use this" fills the record, a
    referee-only update is cleared, and a Rescue committee settles only its own wishes."""
    referee, _match = reapplied
    person = referee.person
    person.group_league = setup["se"]  # so the soccer committee looks after them
    person.save(update_fields=["group_league"])

    # What "Use this" fills in the browser: the application's leagues, posted with the card.
    response = post_person_page(
        host_client,
        public_tournament,
        person,
        {"leagues": [setup["se"].pk, setup["sl"].pk], "wanted_leagues": [setup["sl"].pk]},
    )
    assert response.status_code == 302, response.context["referee_form"].errors
    referee.refresh_from_db()
    assert dict(referee.league_eligibilities.values_list("league_id", "wants")) == {
        setup["se"].pk: False,
        setup["sl"].pk: True,
    }
    person.refresh_from_db()
    # The rows that were not used are kept as they are: the save is the decision.
    assert referee.organizations == [] and not referee.conflicts.exists()
    assert person.referee_answers_decided == person.referee_answers
    assert _rows(referee) == {}

    # Rosa's case: the answers differ from the last decision but nothing else changed. The
    # Approved tab marks her with no Decide button, and the person's page clears the marker.
    _unsettle(referee, setup)
    assert person.wishes_changed_at is None
    approved = reverse("tournament:applications_approved", kwargs={"slug": public_tournament.slug})
    page = client_for("soccer.committee").get(approved)
    [row] = page.context["people"]
    html = page.content.decode()
    assert row.updated and not row.awaits_decision and not row.wishes_changed
    assert "1 updated)" in html and "Updated</span>" in html and ">Save</button>" not in html
    response = post_person_page(client_for("soccer.committee"), public_tournament, person)
    assert response.status_code == 302
    person.refresh_from_db()
    assert person.referee_answers_decided == person.referee_answers
    assert _rows(referee) == {}

    # A Rescue committee takes its own wishes and leaves the referee side for Soccer.
    _unsettle(referee, setup)
    person.refresh_from_db()
    person.wishes_changed_at = timezone.now()  # they sent the form again
    person.preferred_roles = [
        {**role_wish(permission_role(public_tournament, "rescue.judge")), "rank": 1},
        {**role_wish(referee_role(public_tournament)), "rank": 2},
    ]
    person.save(update_fields=["wishes_changed_at", "preferred_roles"])
    response = post_person_page(
        client_for("rescue.committee"), public_tournament, person, assigned_roles=[]
    )
    assert response.status_code == 302
    person.refresh_from_db()
    # Its own wish is settled; the new Referee wish waits for the Soccer committee, with the mark.
    assert person.wishes_changed_at is not None
    assert person.application_decided["wishes"] == person.preferred_roles[:1]
    assert person.referee_answers_decided == {"can": [setup["se"].pk]}  # the referee part did not
    assert _rows(referee)  # the rows wait for organizers and the Soccer committee
    host = staff_snapshot(make_caller("host", public_tournament), public_tournament)
    assert referee_updated_ids(host, [person]) == {person.pk}
    # The marker does not stay stuck for them: a Soccer save settles the rest.
    post_person_page(client_for("soccer.committee"), public_tournament, person)
    person.refresh_from_db()
    assert person.wishes_changed_at is None and person.decided_at is not None
    assert person.application_decided["wishes"] == person.preferred_roles
    assert person.referee_answers_decided == person.referee_answers
    assert _rows(referee) == {}

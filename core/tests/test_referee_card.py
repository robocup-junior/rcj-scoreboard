"""The Soccer referee role, the referee card of the volunteer application (#588) and what an
approval carries from it to the referee record."""

import datetime
import re
import zoneinfo
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from core.forms.join import VolunteerForm, wish_label
from core.models import VolunteerEvent
from core.people.applications import role_wish
from core.people.approval import make_referee
from core.people.default_roles import in_role_order
from core.people.models import Person, Role
from core.people.names import _BUILT_IN
from core.people.referee_answers import NOTE_HEADING, answer_names, describe, keep_decided
from core.people.role_tokens import group_options, role_options
from core.people.service import ensure_referee, permission_role, referee_role
from core.people.updates import referee_rows, referee_updated_ids, shown_state
from core.roles import ROLES, Sport
from core.scopes import staff_snapshot
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TeamFactory,
)
from core.tests.person_page_helpers import person_page_data, person_url
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from soccer.models import Referee
from soccer.models.referee import EXPERIENCED_LEVEL, VERY_EXPERIENCED_LEVEL
from soccer.referees.conflicts import conflict_map
from soccer.referees.experience import fill_level_if_blank, suggested_level
from soccer.tests.factories import (
    MatchFactory,
    MatchRefereeFactory,
    RefereeFactory,
    RefereeLeagueEligibilityFactory,
    StageFactory,
)
from tests.helpers import decide_data, make_caller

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


def _post(client, tournament, *roles, **extra):
    return client.post(
        volunteer_url(tournament),
        {
            "first_name": "Grace",
            "last_name": "Hopper",
            **TICK,
            **wishes(*roles),
            **extra,
        },
    )


def _card(setup, **extra):
    return {
        "organizations": "Gymnasium Nord; Robo Club",
        "home_region": "germany",
        "other_regions": ["austria"],
        "leagues": [setup["se"].pk],
        "wanted_leagues": [setup["sl"].pk],
        "conflict_teams": [setup["beta"].pk],
        "conflict_note": "My cousin's team is not registered yet",
        **extra,
    }


# -- the card on the form ----------------------------------------------------------------


@pytest.mark.sweep
def test_the_form_shows_the_card_and_the_referee_role_is_a_soccer_role(
    client, client_for, volunteer, public_tournament, setup, monkeypatch
):
    """One page load covers the card, its order among the cards, the role lists and the wish
    labels, which all come from the same form."""
    desk = RoleFactory(tournament=public_tournament, name="Desk")
    role = referee_role(public_tournament)
    html = client.get(volunteer_url(public_tournament)).content.decode()
    assert "data-referee-card" in html
    assert f'data-roles="{role.pk}"' in html
    for name in ("organizations", "home_region", "other_regions", "leagues", "conflict_teams"):
        assert f'name="{name}"' in html
    assert "<select" not in html.split("data-referee-card")[1].split("referee_card.js")[0]
    # Without the script the card shows, with a note.
    tag = re.search(r"<section[^>]*id=\"referee-card\"[^>]*>", html).group(0)
    assert "referee-card-nojs" in html and " hidden" not in tag
    titles = re.findall(r'class="panel-title" id="([a-z-]+)-title"', html)
    assert titles == [
        "availability",
        "tshirt",
        "about-you",
        "roles",
        "referee-card",
        "travel-times",
        "anything-else",
        "your-data",
        "questions",
    ]
    # Any signed-in account opens the application; a team's school is not public.
    assert "Alpha" in html and "Beta" in html and "Gymnasium Nord" not in html
    assert 'data-search-label="Find a team"' in html
    assert "Only the organizers and the Soccer committee see these answers." in html

    form = VolunteerForm(tournament=public_tournament)
    assert form.card_role_ids == [role.pk]
    assert isinstance(role, Role) and role.sport == "soccer"

    # The Referee is a Soccer role: one group per sport, with the Soccer built-ins.
    groups = group_options(role_options(public_tournament), list(public_tournament.leagues.all()))
    by_label = {group.label: [option.name for option in group.options] for group in groups}
    assert by_label["Soccer"][0] == "Soccer committee"
    assert by_label["Soccer"][-1] == "Soccer: Referee"
    assert "Built-in roles" not in by_label
    assert [label for label in by_label if label in ("Rescue", "OnStage", "Soccer")] == [
        "Rescue",
        "OnStage",
        "Soccer",
    ]
    assert by_label["General Volunteers"] == [desk.name]
    assert next(group for group in groups if group.label == "Soccer").sport == "soccer"
    # One label pattern, grouped by sport.
    labels = [wish_label(r) for r in form.fields["wish_roles"].queryset]
    sports = [label.split(":")[0] for label in labels if ":" in label]
    assert sports == sorted(sports, key=["Rescue", "OnStage", "Soccer"].index)
    assert "Soccer: Referee" in labels and "Rescue: Judge" in labels
    assert not any("·" in label for label in labels)
    assert wish_label(desk) == "Desk" and wish_label(role) == "Soccer: Referee"
    monkeypatch.setitem(_BUILT_IN, role.name, "Schiedsrichter (Soccer)")
    assert wish_label(role) == "Schiedsrichter (Soccer)"
    # (A join link that enlists referees always shows the card: test_volunteer_accounts_e1.)
    # A custom general role named before "Referee" does not come between it and Soccer's.
    RoleFactory(tournament=public_tournament, name="Aardvark")
    names = [r.name for r in in_role_order(public_tournament.roles.all())]
    soccer = [
        r.name
        for r in in_role_order(public_tournament.roles.all())
        if r.permission and ROLES[r.permission].sport == Sport.SOCCER
    ]
    start = names.index(soccer[0])
    assert names[start : start + len(soccer) + 1] == [*soccer, "Soccer: Referee"]
    assert names[-2:] == ["Aardvark", "Desk"]

    # The wished-role filter of the applications page is grouped the same way.
    page = client_for("host").get(
        reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    )
    filter_groups = dict(page.context["role_choices"])
    assert next(iter(filter_groups)) == "General Volunteers"
    filter_names = {label: [name for name, _ in pairs] for label, pairs in filter_groups.items()}
    assert {"Desk", "Volunteer"} <= set(filter_names["General Volunteers"])
    assert "Referee" in filter_names["Soccer"]
    assert all("Soccer: Referee" not in group for group in filter_names.values())


@pytest.mark.sweep
def test_the_card_is_validated_with_the_referee_wish_only(
    client, volunteer, public_tournament, setup
):
    role = referee_role(public_tournament)

    def errors(**extra):
        data = {"first_name": "Grace", "last_name": "Hopper", **TICK, **wishes(role), **extra}
        form = VolunteerForm(data, tournament=public_tournament)
        form.is_valid()
        return form.errors

    assert "leagues" in errors(), "the wish needs a league"
    assert "home_region" in errors(**_card(setup, home_region="atlantis"))
    others = ["austria", "france", "italy", "spain", "poland"]
    assert "other_regions" in errors(**_card(setup, other_regions=others)), "at most four"

    iso = public_tournament.start_date.isoformat()
    response = _post(
        client, public_tournament, role, available_days=[iso], **{f"from_{iso}": "10:00"}
    )  # a time field with one time only
    assert response.status_code == 200
    html = response.content.decode()
    summary = html.split("data-error-summary")[1].split("</ul>")[0]
    assert "Not sent" in html
    assert "Pick at least one league" in summary  # a referee-card field
    assert "Give both times" in summary  # a time field
    assert 'href="#id_leagues' in summary
    # In the order of the cards on the page: the days, then the referee card.
    assert summary.index("Give both times") < summary.index("Pick at least one league")
    # The time input points at its error, so a screen reader reaching it from the summary hears it.
    tag = re.search(rf'<input[^>]*id="id_to_{iso}"[^>]*>', html).group(0)
    described = re.search(r'aria-describedby="([^"]+)"', tag)
    assert described and f'<span id="{described.group(1)}"' in html

    # With a Runner wish the card is ignored, even when it was filled in and hidden again.
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    response = _post(client, public_tournament, runner, home_region="not-a-region")
    assert response.status_code == 302
    person = Person.objects.get(user=volunteer)
    assert person.referee_answers == {} and not person.offers_to_referee
    person.delete()

    # The league alone is enough; the other fields stay optional.
    response = _post(client, public_tournament, role, leagues=[setup["se"].pk])
    assert response.status_code == 302
    answers = Person.objects.get(user=volunteer).referee_answers
    assert answers["can"] == [setup["se"].pk] and answers["organizations"] == []


@pytest.mark.sweep
def test_the_answers_go_from_the_application_to_the_referee_record(
    client, client_for, volunteer, public_tournament, setup, django_assert_num_queries
):
    """Application, the committees' view of the answers, approval and the record it fills."""
    public_tournament.volunteers_may_decide_requests = False
    public_tournament.save()
    rescue_judge = permission_role(public_tournament, "rescue.judge")
    role = referee_role(public_tournament)
    _post(client, public_tournament, rescue_judge, role, **_card(setup))
    person = Person.objects.get(user=volunteer)
    assert person.referee_answers == {
        "organizations": ["Gymnasium Nord", "Robo Club"],
        "regions": ["germany", "austria"],
        "can": [setup["se"].pk, setup["sl"].pk],
        "want": [setup["sl"].pk],
        "conflict_teams": [setup["beta"].pk],
        "conflict_note": "My cousin's team is not registered yet",
    }
    shown = dict(describe(person))
    assert shown["Organizations"] == "Gymnasium Nord; Robo Club"
    assert shown["Can referee"] == setup["se"].name
    assert shown["Wants to referee"] == setup["sl"].name
    assert "Beta" in shown["Conflicts with teams"]
    assert shown["Other conflicts"] == "My cousin's team is not registered yet"

    people = [
        PersonFactory(
            tournament=public_tournament,
            referee_answers={
                "can": [setup["se"].pk],
                "want": [],
                "conflict_teams": [setup["beta"].pk],
            },
        )
        for _ in range(3)
    ]
    with django_assert_num_queries(2):  # a page of applicants, not one query per applicant
        names = answer_names(people)
        rows = [describe(other, names) for other in people]
    assert all(dict(row)["Can referee"] == setup["se"].name for row in rows)
    for other in people:
        other.delete()

    # Only organizers and the Soccer committee see the answers: a Rescue committee that decides
    # the same applicant (they also wished a Rescue role) reads the application, not the card.
    url = reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    for kind, sees in (("host", True), ("soccer.committee", True), ("rescue.committee", False)):
        page = client_for(kind).get(url)
        assert [p.full_name for p in page.context["people"]] == ["Grace Hopper"], kind
        html = page.content.decode()
        assert ("Gymnasium Nord; Robo Club" in html) is sees, kind
        assert ("My cousin&#x27;s team" in html) is sees, kind
        assert bool(page.context["people"][0].referee_card) is sees, kind

    person.preferred_roles = [
        w for w in person.preferred_roles if w["role_name"] == role_wish(role)["role_name"]
    ]
    person.save(update_fields=["preferred_roles"])
    response = client_for("host").post(
        reverse(
            "tournament:application_decide",
            kwargs={"slug": public_tournament.slug, "pk": person.pk},
        ),
        decide_data(person, "approve"),
    )
    assert response.status_code == 302
    referee = public_tournament.referees.get(person=person)
    assert referee.organizations == ["Gymnasium Nord", "Robo Club"]
    assert referee.regions == ["germany", "austria"]
    wants = dict(referee.league_eligibilities.values_list("league__abbrev", "wants"))
    assert wants == {"SE": False, "SL": True}  # R32: can-only SE, wants SL
    assert list(referee.conflicts.values_list("team__name", flat=True)) == ["Beta"]
    person.refresh_from_db()
    assert f"{NOTE_HEADING}: My cousin's team is not registered yet" in person.notes
    found = conflict_map([referee.pk], [setup["alpha"].pk], tournament_id=public_tournament.pk)
    assert found[referee.pk][setup["alpha"].pk]  # Alpha shares "Gymnasium Nord"
    # A new referee starts with its answers seen.
    assert person.referee_answers_decided == person.referee_answers
    assert _rows(referee) == {}
    # The committee drops a league and a conflict on purpose: they do not come back.
    referee.league_eligibilities.filter(league=setup["se"]).delete()
    referee.conflicts.all().delete()
    assert _rows(referee) == {}
    # Changing an accepted application starts from the card.
    initial = client.get(volunteer_url(public_tournament)).context["form"].initial
    assert initial["organizations"] == ["Gymnasium Nord", "Robo Club"]
    assert (initial["home_region"], initial["other_regions"]) == ("germany", ["austria"])
    assert (initial["leagues"], initial["wanted_leagues"]) == ([setup["se"].pk], [setup["sl"].pk])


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
    leveled.experience.set(_events(public_tournament, 3))
    referee = ensure_referee(leveled)
    assert referee.experience_level == Decimal("3.0")
    referee.experience_level = Decimal("1.5")
    referee.save(update_fields=["experience_level"])
    leveled.experience.set(_events(public_tournament, 8))
    ensure_referee(leveled)
    referee.refresh_from_db()
    assert referee.experience_level == Decimal("1.5")

    # A referee without a level follows later ticks, and the person's page prefills it.
    blank = RefereeFactory(tournament=public_tournament)
    assert fill_level_if_blank(blank) is False  # nothing ticked: not assessed
    blank.person.experience.set(_events(public_tournament, 5))
    assert fill_level_if_blank(blank) is True
    assert blank.experience_level == Decimal("4.0")
    other = RefereeFactory(tournament=public_tournament)
    other.person.experience.set(_events(public_tournament, 3))
    assert Referee.objects.get(pk=other.pk).experience_level is None
    url = reverse(
        "tournament:person_edit",
        kwargs={"slug": public_tournament.slug, "pk": other.person_id},
    )
    form = host_client.get(url).context["referee_form"]
    assert form.initial["experience_level"] == Decimal("3.0")
    assert "Prefilled with 3.0" in form.fields["experience_level"].help_text


def _events(tournament, n):
    return [
        VolunteerEvent.objects.get_or_create(
            tournament=tournament, name=f"RoboCup {2000 + i}", year=2000 + i
        )[0]
        for i in range(n)
    ]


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


@pytest.mark.sweep
def test_a_new_application_shows_as_rows_the_committee_decides_on(
    client_for, host_client, public_tournament, setup, reapplied
):
    """The rows a new application adds to an approved referee, who sees them, and that looking
    or saving the page as it stands changes nothing about the record."""
    public_tournament.volunteers_may_decide_requests = False
    public_tournament.save()
    referee, match = reapplied
    person = referee.person
    page_url = reverse(
        "tournament:person_edit", kwargs={"slug": public_tournament.slug, "pk": person.pk}
    )

    rows = _rows(referee)
    # Only what the application changed since the last decision and the record lacks.
    assert set(rows) == {"leagues", "organizations", "conflict_teams", "conflict_note"}
    assert setup["sl"].name in rows["leagues"].now and setup["sl"].name not in rows["leagues"].was
    assert rows["conflict_teams"].now == f"adds Alpha ({setup['se'].abbrev})"
    assert match.code in rows["conflict_teams"].extra  # the match they referee against them
    assert rows["conflict_note"].actions == ("keep",)

    for kind, sees in (("host", True), ("soccer.committee", True), ("rescue.committee", False)):
        staff = staff_snapshot(make_caller(kind, public_tournament), public_tournament)
        assert (person.pk in referee_updated_ids(staff, [person])) is sees, kind
    page = client_for("host").get(
        reverse(
            "tournament:referee_detail",
            kwargs={"slug": public_tournament.slug, "pk": referee.pk},
        ),
        follow=True,
    )
    html = page.content.decode()
    assert page.redirect_chain[-1][0].startswith(page_url)
    assert html.count("data-field-update") >= 4 and "Go to the first" in html
    assert set(page.context["update_rows"]) == set(rows)
    assert client_for("rescue.committee").get(page_url).status_code == 403
    assert referee.match_assignments.filter(match=match).exists(), "looking unassigned nothing"

    # Staff save the person's page as it stands, and the role is given again: no change.
    before = referee_state(referee)
    response = post_person_page(host_client, public_tournament, person)
    assert response.status_code == 302, response.context["form"].errors
    make_referee(person, None, None, by=None, actor=None)
    after = referee_state(referee)
    assert after == before, "\n".join(
        f"{name}: {before[name]!r} -> {after[name]!r}"
        for name in before
        if before[name] != after[name]
    )
    assert NOTE_HEADING not in person.notes

    # A choice the committee made stays made: they never gave the second league and took Alpha
    # off on purpose, and it does not come back.
    keep_decided(person)
    assert not referee.conflicts.exists()
    assert not referee.league_eligibilities.filter(league=setup["sl"]).exists()
    assert _rows(referee) == {}
    # A dropped organization shows as a row, and a longer note in full.
    referee.organizations = ["Robo Club", "Nord"]
    referee.save(update_fields=["organizations"])
    person.referee_answers = {**person.referee_answers, "organizations": ["Robo Club", "Nord"]}
    person.save(update_fields=["referee_answers"])
    keep_decided(person)
    note = "My cousin plays for Alpha, and a friend plays for Beta."
    person.referee_answers = {
        **person.referee_answers,
        "organizations": ["Robo Club"],
        "conflict_note": note,
    }
    person.save(update_fields=["referee_answers"])
    rows = _rows(referee)
    assert rows["organizations"].was == "Robo Club; Nord"
    assert rows["organizations"].now == "Robo Club"
    assert rows["conflict_note"].now == note


def test_saving_the_persons_page_settles_the_updated_rows(
    host_client, client_for, public_tournament, setup, reapplied
):
    """Each save of the person's page is the decision: "Use this" fills the record, a
    referee-only update is cleared, and a Rescue committee settles only its own wishes."""
    public_tournament.volunteers_may_decide_requests = False
    public_tournament.save()
    referee, _match = reapplied
    person = referee.person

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

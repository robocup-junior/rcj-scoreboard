"""The Soccer referee role, the referee card of the volunteer application (#588) and what an
approval carries from it to the referee record."""

import re
from decimal import Decimal

import pytest
from django.urls import reverse

from core.forms.join import VolunteerForm, wish_label
from core.models import JoinLink, VolunteerEvent
from core.people.applications import role_wish
from core.people.models import Person, Role
from core.people.referee_answers import NOTE_HEADING, answer_names, describe
from core.people.service import (
    ensure_referee,
    group_options,
    permission_role,
    referee_role,
    role_options,
)
from core.tests.factories import (
    LeagueFactory,
    PersonFactory,
    RoleFactory,
    TeamFactory,
)
from core.tests.person_page_helpers import post_person_page
from core.tests.volunteer_form_helpers import TICK, volunteer_url, wishes
from core.tests.volunteer_form_helpers import clear_cache as clear_cache
from core.tests.volunteer_form_helpers import volunteer as volunteer
from soccer.referees.conflicts import conflict_map
from soccer.referees.experience import fill_level_if_blank, suggested_level
from soccer.tests.factories import RefereeFactory
from tests.helpers import decide_data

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


# -- the Referee role is a Soccer role -------------------------------------------------


def test_the_referee_role_is_listed_under_soccer_not_under_general_roles(public_tournament):
    desk = RoleFactory(tournament=public_tournament, name="Desk")
    groups = group_options(role_options(public_tournament), list(public_tournament.leagues.all()))
    by_label = {group.label: [option.name for option in group.options] for group in groups}
    assert "Soccer: Referee" in by_label["Soccer"]
    # With the Soccer built-ins, not apart from them: one group per sport, no "Built-in roles".
    assert (
        by_label["Soccer"][0] == "Soccer committee" and by_label["Soccer"][-1] == "Soccer: Referee"
    )
    assert "Built-in roles" not in by_label
    assert [label for label in by_label if label in ("Rescue", "OnStage", "Soccer")] == [
        "Rescue",
        "OnStage",
        "Soccer",
    ]
    assert by_label["General Volunteers"] == [desk.name]
    assert next(group for group in groups if group.label == "Soccer").sport == "soccer"


# -- the card on the form ----------------------------------------------------------------


def test_the_card_is_on_the_page_and_its_fields_are_pick_lists(
    client, volunteer, public_tournament, setup
):
    html = client.get(volunteer_url(public_tournament)).content.decode()
    assert "data-referee-card" in html
    assert f'data-roles="{referee_role(public_tournament).pk}"' in html
    for name in ("organizations", "home_region", "other_regions", "leagues", "conflict_teams"):
        assert f'name="{name}"' in html
    assert "<select" not in html.split("data-referee-card")[1].split("referee_card.js")[0]
    # Without the script the card shows, with a note.
    tag = re.search(r"<section[^>]*id=\"referee-card\"[^>]*>", html).group(0)
    assert "referee-card-nojs" in html and " hidden" not in tag


def test_a_join_link_that_enlists_referees_always_shows_the_card(
    client, volunteer, public_tournament, setup
):
    link = JoinLink.create_for(
        public_tournament, label="Refs", roles=[referee_role(public_tournament)]
    )
    form = client.get(reverse("core:join_code", kwargs={"code": link.code})).context["form"]
    assert form.card_always and "leagues" in form.fields


def test_nothing_of_the_card_is_asked_while_the_referee_is_not_wished(
    client, volunteer, public_tournament, setup
):
    runner = RoleFactory(tournament=public_tournament, name="Runner")
    # A league is required with the Referee wish; with a Runner wish the card is ignored, even
    # when it was filled in and hidden again.
    response = _post(client, public_tournament, runner, home_region="not-a-region")
    assert response.status_code == 302
    person = Person.objects.get(user=volunteer)
    assert person.referee_answers == {}
    assert not person.offers_to_referee


def test_the_referee_wish_needs_a_league_and_the_other_fields_stay_optional(
    client, volunteer, public_tournament, setup
):
    response = _post(client, public_tournament, referee_role(public_tournament))
    assert response.status_code == 200
    assert "leagues" in response.context["form"].errors
    assert not Person.objects.filter(user=volunteer).exists()
    response = _post(
        client, public_tournament, referee_role(public_tournament), leagues=[setup["se"].pk]
    )
    assert response.status_code == 302
    answers = Person.objects.get(user=volunteer).referee_answers
    assert answers["can"] == [setup["se"].pk] and answers["organizations"] == []


def test_a_bad_region_on_the_card_is_refused_only_with_the_referee_wish(
    client, volunteer, public_tournament, setup
):
    response = _post(
        client,
        public_tournament,
        referee_role(public_tournament),
        **_card(setup, home_region="atlantis"),
    )
    assert "home_region" in response.context["form"].errors


def test_at_most_four_other_regions(client, volunteer, public_tournament, setup):
    others = ["austria", "france", "italy", "spain", "poland"]
    response = _post(
        client,
        public_tournament,
        referee_role(public_tournament),
        **_card(setup, other_regions=others),
    )
    assert "other_regions" in response.context["form"].errors


def test_the_answers_are_stored_and_shown_to_the_decider(
    client, volunteer, public_tournament, setup
):
    _post(client, public_tournament, referee_role(public_tournament), **_card(setup))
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


def test_describing_a_page_of_applicants_takes_two_queries(
    client, volunteer, public_tournament, setup, django_assert_num_queries
):
    people = []
    for _ in range(3):
        person = PersonFactory(
            tournament=public_tournament,
            referee_answers={
                "can": [setup["se"].pk],
                "want": [],
                "conflict_teams": [setup["beta"].pk],
            },
        )
        people.append(person)
    with django_assert_num_queries(2):
        names = answer_names(people)
        rows = [describe(person, names) for person in people]
    assert all(dict(row)["Can referee"] == setup["se"].name for row in rows)


def test_the_application_review_lists_the_card(
    client_for, public_tournament, setup, volunteer, client
):
    _post(client, public_tournament, referee_role(public_tournament), **_card(setup))
    page = client_for("host").get(
        reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    )
    html = page.content.decode()
    assert "Gymnasium Nord; Robo Club" in html and "My cousin&#x27;s team" in html


def test_only_organizers_and_the_soccer_committee_see_the_answers_on_the_applications(
    client_for, public_tournament, setup, volunteer, client
):
    """The card promises it: a Rescue committee that decides the same applicant (they also
    wished a Rescue role) reads the application, not the referee's answers."""
    public_tournament.volunteers_may_decide_requests = False
    public_tournament.save()
    rescue_judge = permission_role(public_tournament, "rescue.judge")
    _post(client, public_tournament, rescue_judge, referee_role(public_tournament), **_card(setup))
    url = reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    for kind, sees in (("host", True), ("soccer.committee", True), ("rescue.committee", False)):
        page = client_for(kind).get(url)
        assert [p.full_name for p in page.context["people"]] == ["Grace Hopper"], kind
        html = page.content.decode()
        assert ("Gymnasium Nord" in html) is sees, kind
        assert ("My cousin&#x27;s team" in html) is sees, kind
        assert bool(page.context["people"][0].referee_card) is sees, kind


def test_the_wished_role_filter_of_the_applications_is_grouped_by_sport(
    client_for, public_tournament
):
    RoleFactory(tournament=public_tournament, name="Desk")
    page = client_for("host").get(
        reverse("tournament:applications", kwargs={"slug": public_tournament.slug})
    )
    groups = dict(page.context["role_choices"])
    assert next(iter(groups)) == "General Volunteers"
    assert [label for label in groups if label in ("Rescue", "OnStage", "Soccer")] == [
        "Rescue",
        "OnStage",
        "Soccer",
    ]
    names = {label: [name for name, _ in pairs] for label, pairs in groups.items()}
    assert {"Desk", "Volunteer"} <= set(names["General Volunteers"])
    assert "Referee" in names["Soccer"] and "Referee" not in names["General Volunteers"]
    assert all("Soccer: Referee" not in group for group in names.values())


def test_changing_an_accepted_application_starts_from_the_card(
    client, volunteer, public_tournament, setup
):
    _post(client, public_tournament, referee_role(public_tournament), **_card(setup))
    person = Person.objects.get(user=volunteer)
    person.status = Person.Status.APPROVED
    person.save(update_fields=["status"])
    initial = client.get(volunteer_url(public_tournament)).context["form"].initial
    assert initial["organizations"] == ["Gymnasium Nord", "Robo Club"]
    assert (initial["home_region"], initial["other_regions"]) == ("germany", ["austria"])
    assert (initial["leagues"], initial["wanted_leagues"]) == ([setup["se"].pk], [setup["sl"].pk])


# -- approval fills the referee record ---------------------------------------------------


def test_approval_carries_every_answer_to_the_referee(
    client, client_for, volunteer, public_tournament, setup
):
    _post(client, public_tournament, referee_role(public_tournament), **_card(setup))
    person = Person.objects.get(user=volunteer)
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


def test_an_organization_match_still_flags_a_conflict(
    client, client_for, volunteer, public_tournament, setup
):
    _post(client, public_tournament, referee_role(public_tournament), **_card(setup))
    person = Person.objects.get(user=volunteer)
    client_for("host").post(
        reverse(
            "tournament:application_decide",
            kwargs={"slug": public_tournament.slug, "pk": person.pk},
        ),
        decide_data(person, "approve"),
    )
    referee = public_tournament.referees.get(person=person)
    found = conflict_map([referee.pk], [setup["alpha"].pk], tournament_id=public_tournament.pk)
    assert found[referee.pk][setup["alpha"].pk]  # Alpha shares "Gymnasium Nord"


def test_a_referee_set_up_by_a_host_keeps_what_the_host_entered(public_tournament, setup):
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
    # The committee owns an existing record: the answers add no league either.
    assert not referee.league_eligibilities.exists()


@pytest.fixture
def reapplied(public_tournament, setup):
    """An approved referee limited to the SE league and assigned to a match of Alpha, whose
    application now names a second league (SL), Alpha as a conflict, an organization and a
    note."""
    import datetime
    import zoneinfo

    from soccer.tests.factories import (
        MatchFactory,
        MatchRefereeFactory,
        RefereeLeagueEligibilityFactory,
        StageFactory,
    )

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


def test_a_new_application_never_changes_an_existing_referee(
    host_client, public_tournament, setup, reapplied
):
    from core.people.approval import make_referee

    referee, _match = reapplied
    person = referee.person
    before = referee_state(referee)
    # Staff save the person's page as it stands, and the role is given again.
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


def _decide(client, tournament, person, roles=None):
    return client.post(
        reverse(
            "tournament:application_decide",
            kwargs={"slug": tournament.slug, "pk": person.pk},
        ),
        decide_data(person, "approve", **({"roles_shown": "1"} if roles is not None else {})),
    )


def _rows(referee):
    from core.people.updates import referee_rows

    return {row.key: row for row in referee_rows(referee)}


def test_the_committee_sees_the_updated_fields_and_nobody_else_does(
    client_for, public_tournament, setup, reapplied
):
    from core.people.updates import referee_updated_ids
    from core.scopes import staff_snapshot
    from tests.helpers import make_caller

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
    for kind in ("host", "soccer.committee"):
        page = client_for(kind).get(
            reverse(
                "tournament:referee_detail",
                kwargs={"slug": public_tournament.slug, "pk": referee.pk},
            ),
            follow=True,
        )
        html = page.content.decode()
        assert page.redirect_chain[-1][0].startswith(page_url)
        assert html.count("data-field-update") >= 4 and "Go to the first" in html, kind
        assert set(page.context["update_rows"]) == set(rows)
    assert client_for("rescue.committee").get(page_url).status_code == 403
    # Nothing was unassigned by looking.
    assert referee.match_assignments.filter(match=match).exists()


def test_use_this_applies_to_the_record_and_the_save_settles_the_rows(
    host_client, public_tournament, setup, reapplied
):
    from core.tests.person_page_helpers import post_person_page

    referee, _match = reapplied
    # What "Use this" fills in the browser: the application's leagues, posted with the card.
    response = post_person_page(
        host_client,
        public_tournament,
        referee.person,
        {"leagues": [setup["se"].pk, setup["sl"].pk], "wanted_leagues": [setup["sl"].pk]},
    )
    assert response.status_code == 302, response.context["referee_form"].errors
    referee.refresh_from_db()
    assert dict(referee.league_eligibilities.values_list("league_id", "wants")) == {
        setup["se"].pk: False,
        setup["sl"].pk: True,
    }
    referee.person.refresh_from_db()
    # The rows that were not used are kept as they are: the save is the decision.
    assert referee.organizations == [] and not referee.conflicts.exists()
    assert referee.person.referee_answers_decided == referee.person.referee_answers
    assert _rows(referee) == {}


def test_a_referee_only_update_is_cleared_by_the_save_of_the_persons_page(
    client_for, public_tournament, setup, reapplied
):
    """Rosa's case: the answers differ from the last decision but nothing else changed. The
    Approved tab marks her with no Decide button, and the person's page clears the marker."""
    from core.tests.person_page_helpers import post_person_page

    public_tournament.volunteers_may_decide_requests = False
    public_tournament.save()
    referee, _match = reapplied
    person = referee.person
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
    page = client_for("soccer.committee").get(approved)
    assert not page.context["people"][0].updated
    assert "1 updated)" not in page.content.decode()


def test_a_rescue_committee_takes_its_own_wishes_and_leaves_the_referee_side_for_soccer(
    client_for, public_tournament, setup, reapplied
):
    from django.utils import timezone

    from core.people.updates import referee_updated_ids
    from core.scopes import staff_snapshot
    from core.tests.person_page_helpers import post_person_page
    from tests.helpers import make_caller

    referee, _match = reapplied
    person = referee.person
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


def test_a_choice_the_committee_made_stays_made(public_tournament, setup, reapplied):
    from core.people.referee_answers import keep_decided

    referee, _ = reapplied
    keep_decided(referee.person)
    # They never gave the second league and took Alpha off on purpose: it does not come back.
    assert not referee.conflicts.exists()
    assert not referee.league_eligibilities.filter(league=setup["sl"]).exists()
    assert _rows(referee) == {}


def test_a_dropped_organization_shows_as_a_row_and_a_longer_note_in_full(
    public_tournament, reapplied
):
    from core.people.referee_answers import keep_decided

    referee, _ = reapplied
    person = referee.person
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
    assert (
        rows["organizations"].was == "Robo Club; Nord" and rows["organizations"].now == "Robo Club"
    )
    assert rows["conflict_note"].now == note


def test_a_new_referee_starts_with_its_answers_seen(
    client, client_for, volunteer, public_tournament, setup
):
    _post(client, public_tournament, referee_role(public_tournament), **_card(setup))
    person = Person.objects.get(user=volunteer)
    _decide(client_for("host"), public_tournament, person)
    person.refresh_from_db()
    assert person.referee_answers_decided == person.referee_answers
    referee = public_tournament.referees.get(person=person)
    assert _rows(referee) == {}
    # The committee drops a league and a conflict on purpose: they do not come back.
    referee.league_eligibilities.filter(league=setup["se"]).delete()
    referee.conflicts.all().delete()
    assert _rows(referee) == {}


# -- the experience level -----------------------------------------------------------------


@pytest.mark.parametrize(
    "ticked, level",
    [
        (0, None),
        (1, "1.0"),
        (2, "2.0"),
        (3, "3.0"),
        (4, "3.0"),
        (5, "4.0"),
        (8, "5.0"),
        (12, "5.0"),
    ],
)
def test_the_level_is_suggested_from_the_ticked_past_tournaments(ticked, level):
    assert suggested_level(ticked) == (Decimal(level) if level else None)


def test_three_ticks_reach_the_experienced_level_and_five_the_very_experienced_one(
    public_tournament,
):
    from soccer.models.referee import EXPERIENCED_LEVEL, VERY_EXPERIENCED_LEVEL

    assert suggested_level(3) >= EXPERIENCED_LEVEL and suggested_level(2) < EXPERIENCED_LEVEL
    assert suggested_level(5) >= VERY_EXPERIENCED_LEVEL > suggested_level(4)


def _events(tournament, n):
    return [
        VolunteerEvent.objects.get_or_create(
            tournament=tournament, name=f"RoboCup {2000 + i}", year=2000 + i
        )[0]
        for i in range(n)
    ]


def test_a_new_referee_gets_the_suggested_level_and_staff_can_change_it(public_tournament):
    person = PersonFactory(tournament=public_tournament)
    person.experience.set(_events(public_tournament, 3))
    referee = ensure_referee(person)
    assert referee.experience_level == Decimal("3.0")
    referee.experience_level = Decimal("1.5")
    referee.save(update_fields=["experience_level"])
    person.experience.set(_events(public_tournament, 8))
    ensure_referee(person)
    referee.refresh_from_db()
    assert referee.experience_level == Decimal("1.5")  # a level staff set is never replaced


def test_a_referee_without_a_level_follows_later_ticks(public_tournament):
    referee = RefereeFactory(tournament=public_tournament)
    assert fill_level_if_blank(referee) is False  # nothing ticked: not assessed
    referee.person.experience.set(_events(public_tournament, 5))
    assert fill_level_if_blank(referee) is True
    assert referee.experience_level == Decimal("4.0")


def test_the_referee_card_prefills_a_blank_level_from_the_ticks(host_client, public_tournament):
    from soccer.models import Referee

    referee = RefereeFactory(tournament=public_tournament)
    referee.person.experience.set(_events(public_tournament, 3))
    assert Referee.objects.get(pk=referee.pk).experience_level is None
    url = reverse(
        "tournament:person_edit",
        kwargs={"slug": public_tournament.slug, "pk": referee.person_id},
    )
    form = host_client.get(url).context["referee_form"]
    assert form.initial["experience_level"] == Decimal("3.0")
    assert "Prefilled with 3.0" in form.fields["experience_level"].help_text


# -- giving and taking the role ----------------------------------------------------------


def test_the_form_class_asks_the_card_from_the_referee_role(public_tournament, setup):
    role = referee_role(public_tournament)
    form = VolunteerForm(tournament=public_tournament)
    assert form.card_role_ids == [role.pk]
    assert isinstance(role, Role) and role.sport == "soccer"


def test_a_long_conflict_note_never_pushes_the_notes_past_their_limit(public_tournament):
    from core.people.models import Person as PersonModel

    limit = PersonModel._meta.get_field("notes").max_length
    person = PersonFactory(
        tournament=public_tournament,
        notes="x" * (limit - 120),
        referee_answers={"conflict_note": "family " * 70, "can": [], "want": []},
    )
    ensure_referee(person)
    person.refresh_from_db()
    assert len(person.notes) <= limit and NOTE_HEADING in person.notes
    person.full_clean()  # the person form can still save it
    # No room left: nothing is appended, and the full text stays in the answers.
    full = PersonFactory(
        tournament=public_tournament,
        notes="y" * limit,
        referee_answers={"conflict_note": "family"},
    )
    ensure_referee(full)
    full.refresh_from_db()
    assert full.notes == "y" * limit and full.referee_answers["conflict_note"] == "family"


# -- the application form as cards (#590 redesign) ----------------------------------------------


def test_the_form_is_one_card_per_section_in_order(client, volunteer, public_tournament, setup):
    html = client.get(volunteer_url(public_tournament)).content.decode()
    titles = re.findall(r'class="panel-title" id="([a-z-]+)-title"', html)
    assert titles == [
        "about-you",
        "roles",
        "referee-card",
        "availability",
        "anything-else",
        "your-data",
    ]
    assert "Apply to volunteer" in html and "Send request" in html


def test_the_error_summary_lists_the_card_and_time_errors(
    client, volunteer, public_tournament, setup
):
    iso = public_tournament.start_date.isoformat()
    response = _post(
        client,
        public_tournament,
        referee_role(public_tournament),
        available_days=[iso],
        **{f"from_{iso}": "10:00"},  # one time only
    )
    assert response.status_code == 200
    html = response.content.decode()
    summary = html.split("data-error-summary")[1].split("</ul>")[0]
    assert "Not sent" in html
    assert "Pick at least one league" in summary  # a referee-card field
    assert "Give both times" in summary  # a time field
    assert 'href="#id_leagues' in summary
    # In the order of the cards on the page: the referee card, then the days.
    assert summary.index("Pick at least one league") < summary.index("Give both times")
    # The time input points at its error, so a screen reader reaching it from the summary hears it.
    tag = re.search(rf'<input[^>]*id="id_to_{iso}"[^>]*>', html).group(0)
    described = re.search(r'aria-describedby="([^"]+)"', tag)
    assert described and f'<span id="{described.group(1)}"' in html


def test_the_referee_wish_is_left_out_of_a_link_that_signs_referees_up(
    client, volunteer, public_tournament, setup
):
    link = JoinLink.create_for(
        public_tournament, label="Refs", roles=[referee_role(public_tournament)]
    )
    form = client.get(reverse("core:join_code", kwargs={"code": link.code})).context["form"]
    assert referee_role(public_tournament) not in form.fields["wish_roles"].queryset
    assert form.card_always


def test_the_wish_list_is_grouped_by_sport_with_one_label_pattern(public_tournament, setup):
    labels = [
        wish_label(r)
        for r in VolunteerForm(tournament=public_tournament).fields["wish_roles"].queryset
    ]
    sports = [label.split(":")[0] for label in labels if ":" in label]
    assert sports == sorted(sports, key=["Rescue", "OnStage", "Soccer"].index)
    assert "Soccer: Referee" in labels and not any("·" in label for label in labels)
    assert "Rescue: Judge" in labels  # "Rescue judge" in the same pattern
    desk = RoleFactory(tournament=public_tournament, name="Desk")
    assert wish_label(desk) == "Desk"
    assert wish_label(referee_role(public_tournament)) == "Soccer: Referee"


def test_the_card_names_teams_without_their_schools(client, volunteer, public_tournament, setup):
    """Any signed-in account opens the application; a team's school is not public."""
    html = client.get(volunteer_url(public_tournament)).content.decode()
    assert "Alpha" in html and "Beta" in html
    assert "Gymnasium Nord" not in html
    assert 'data-search-label="Find a team"' in html
    assert "Only the organizers and the Soccer committee see these answers." in html


def test_every_role_list_keeps_the_referee_with_the_soccer_roles(public_tournament):
    """A custom general role named before "Referee" must not come between it and Soccer's."""
    from core.people.default_roles import in_role_order
    from core.roles import ROLES, Sport

    RoleFactory(tournament=public_tournament, name="Aardvark")
    roles = in_role_order(public_tournament.roles.all())
    labels = [role.name for role in roles]
    soccer = [r.name for r in roles if r.permission and ROLES[r.permission].sport == Sport.SOCCER]
    start = labels.index(soccer[0])
    assert labels[start : start + len(soccer) + 1] == [*soccer, "Soccer: Referee"]
    assert labels[-1] == "Aardvark"

"""The founder path: starting a region, what the check asks for and who overrules it, what
waits for the check, the entry in the list of regions, and the ways in from the home page."""

import contextlib
import datetime

import pytest
from django.contrib.auth.models import AnonymousUser
from django.core import mail
from django.urls import reverse

from core.tests.factories import UserFactory
from regional import access, existing, founding, invitations
from regional.ballot import service
from regional.forms.existing import ExistingRegionForm
from regional.forms.founding import RegionForm, ReviewForm, StartForm
from regional.models import Election, Member, Profile, Region
from regional.tests.factories import (
    InstitutionFactory,
    MemberFactory,
    RegionFactory,
    SeatFactory,
    StandInTeamFactory,
)

pytestmark = pytest.mark.django_db

WAYS = ["new", "team", "start"]


def _proposal(**changes) -> dict:
    values = {
        "name": "Alpine Region",
        "countries": ["AT"],
        "leagues": ["junior-soccer"],
        "website": "",
        "listed_as": "",
        "previous_contact": "Two national tournaments.",
        "motivation": "Teams travel far.",
        "organizational_affiliation": "A school network.",
        "institutional_support": "Three schools.",
        "participants": "Twelve teams.",
    }
    return {**values, **changes}


def _founding_region(*, ready=0, unconfirmed=0, unsigned=0, teams=(), **values) -> Region:
    """A region being founded that names Junior Soccer and Rescue, with this many institutions
    of each kind and a confirmed team of a confirmed institution in each league of ``teams``."""
    region = RegionFactory(state=Region.State.FOUNDING, **values)
    InstitutionFactory.create_batch(ready, region=region)
    InstitutionFactory.create_batch(unconfirmed, region=region, confirmed_at=None)
    InstitutionFactory.create_batch(unsigned, region=region, letter_signed_at=None)
    for league in teams:
        StandInTeamFactory(
            institution=InstitutionFactory(region=region, letter_signed_at=None), league=league
        )
    return region


def _passing_region(**values) -> Region:
    """A region being founded that lacks nothing for the check."""
    region = _founding_region(ready=2, teams=["junior-soccer", "junior-rescue"], **values)
    founder = MemberFactory(region=region, founder=Member.Founder.YES)
    InstitutionFactory(region=region, admin=founder.user)
    return region


def _tie(region: Region, tie: str, founder=Member.Founder.YES) -> None:
    """A person of ``region`` who is tied to it in the way ``tie`` names. The institutions
    made here have no letter, so none of them counts as one of the three."""
    user = MemberFactory(region=region, founder=founder).user

    def school(**values):
        return InstitutionFactory(region=region, letter_signed_at=None, **values)

    if tie == "confirmed institution":
        school(admin=user)
    elif tie == "unconfirmed institution":
        school(admin=user, confirmed_at=None)
    elif tie == "confirmed team":
        StandInTeamFactory(institution=school(), mentor=user, league="junior-onstage")
    elif tie == "team of an unconfirmed institution":
        StandInTeamFactory(institution=school(confirmed_at=None), mentor=user)
    elif tie == "team its institution has not confirmed":
        StandInTeamFactory(institution=school(), mentor=user, confirmed_at=None)


@pytest.mark.parametrize("name", ["Start", "Add", "Alpine Region"])
def test_a_new_region_gets_an_address_that_is_neither_reserved_nor_taken(user, name):
    RegionFactory(slug="alpine-region")

    region = founding.start_region(user, region=_proposal(name=name), person={})

    assert region.slug not in {*founding.RESERVED_SLUGS, "alpine-region"}
    assert region.members.get(user=user).is_founder


@pytest.mark.parametrize(
    ("changes", "created"),
    [
        ({"name": "alpine region", "countries": ["CH"]}, False),
        ({"name": "Other", "countries": ["AT", "DE"]}, False),
        ({"name": "Other", "countries": ["AT"], "separate": "on"}, True),
        ({"name": "Other", "countries": ["CH"]}, True),
        ({"name": "Switzerland", "countries": ["CH"]}, True),
        # A name of the scoreboard's list belongs to a region that exists already.
        ({"name": "austria", "countries": ["CH"]}, False),
        ({"name": "New Zealand", "countries": ["CH"]}, False),
    ],
)
def test_a_region_starts_unless_its_area_is_being_founded_or_its_name_is_a_listed_region(
    client, user, changes, created
):
    RegionFactory(name="Alpine Region", countries=["AT"], state=Region.State.FOUNDING)
    client.force_login(user)
    person = {
        "profile_first_name": "Ada",
        "profile_last_name": "Founder",
        "profile_affiliation": "A school",
    }

    client.post(reverse("regional:start"), {**_proposal(**changes), **person})

    assert Region.objects.filter(created_by=user).exists() is created


@pytest.mark.parametrize(
    ("first_name", "affiliation", "asked"),
    [
        ("", "", ["profile_first_name", "profile_last_name", "profile_affiliation"]),
        ("Ada", "", ["profile_affiliation"]),
        ("", "A club", ["profile_first_name", "profile_last_name"]),
        ("Ada", "A club", []),
    ],
)
def test_the_long_form_asks_about_the_founder_only_what_the_account_lacks(
    first_name, affiliation, asked
):
    user = UserFactory(first_name=first_name)
    if affiliation:
        Profile.objects.create(user=user, affiliation=affiliation, bio="Kept.")
    answers = {name: "Typed" for name in asked}

    form = StartForm({**_proposal(), **answers}, user=user)
    sections = {section["id"]: section["fields"] for section in form.sections}
    assert form.is_valid(), form.errors
    region = form.save()

    user.refresh_from_db()
    assert [field.name for field in sections["you"]] == asked
    assert (user.first_name, user.regional_profile.affiliation) == (
        first_name or "Typed",
        affiliation or "Typed",
    )
    assert user.regional_profile.bio == ("Kept." if affiliation else "")
    assert region.members.get(user=user).is_founder


def test_an_edit_of_a_page_somebody_else_saved_meanwhile_is_refused(client):
    region = RegionFactory(state=Region.State.FOUNDING, **_proposal())
    founder = MemberFactory(region=region, founder=Member.Founder.YES).user
    client.force_login(founder)
    url = reverse("regional:edit", args=[region.slug])
    token = client.get(url).context["form"]["token"].value()

    first = client.post(url, {**_proposal(motivation="Mine."), "token": token})
    second = client.post(url, {**_proposal(motivation="Theirs."), "token": token})

    region.refresh_from_db()
    assert (first.status_code, region.motivation) == (302, "Mine.")
    assert second.context["form"].stale


@pytest.mark.parametrize(
    ("tie", "founder", "enough"),
    [
        ("confirmed institution", Member.Founder.YES, True),
        ("confirmed team", Member.Founder.YES, True),
        ("unconfirmed institution", Member.Founder.YES, False),
        ("team of an unconfirmed institution", Member.Founder.YES, False),
        ("team its institution has not confirmed", Member.Founder.YES, False),
        ("nothing", Member.Founder.YES, False),
        ("confirmed institution", Member.Founder.ASKED, False),
    ],
)
def test_one_founder_from_a_confirmed_institution_or_a_confirmed_team_is_enough(
    tie, founder, enough
):
    region = RegionFactory(state=Region.State.FOUNDING)
    _tie(region, "nothing")
    _tie(region, tie, founder)

    check = founding.check_of(region)

    assert bool(check.backed) is enough
    assert (2 in check.open_steps) is not enough


@pytest.mark.parametrize(
    ("setup", "open_steps"),
    [
        ({"ready": 3, "teams": ["junior-soccer", "junior-rescue"]}, []),
        ({"ready": 2, "unconfirmed": 1, "teams": ["junior-soccer", "junior-rescue"]}, [3]),
        ({"ready": 2, "unsigned": 1, "teams": ["junior-soccer", "junior-rescue"]}, [3]),
        ({"ready": 3, "teams": ["junior-soccer"]}, [4]),
        ({"ready": 3, "teams": [], "leagues": ["major-soccer-ssl"]}, []),
    ],
)
def test_the_check_asks_for_three_ready_institutions_and_a_team_in_each_junior_league(
    setup, open_steps
):
    region = _founding_region(**setup)
    _tie(region, "confirmed institution")

    check = founding.check_of(region)

    assert check.open_steps == open_steps
    assert len(check.missing) == len(open_steps)


@pytest.mark.parametrize(
    ("passing", "action", "reason", "valid"),
    [
        (True, founding.CHECK, "", True),
        (False, founding.CHECK, "", False),
        (False, founding.OVERRULE, "", False),
        (False, founding.OVERRULE, "  ", False),
        (False, founding.OVERRULE, "Its school confirms the team after the holidays.", True),
        (True, founding.OVERRULE, "No reason to.", False),
    ],
)
def test_a_failed_check_is_overruled_only_with_a_written_reason(passing, action, reason, valid):
    region = _passing_region() if passing else _founding_region()

    form = ReviewForm({"note": "", "reason": reason}, region=region, action=action)

    assert form.is_valid() is valid


def test_an_overruled_check_is_stored_and_the_founders_read_why(client, admin_user):
    region = _founding_region()
    founder = MemberFactory(region=region, founder=Member.Founder.YES).user
    client.force_login(admin_user)
    url = reverse("regional:review", args=[region.slug])
    token = client.get(url).context["form"]["token"].value()

    client.post(url, {"action": "overrule", "reason": "Known people.", "token": token})
    region.refresh_from_db()
    overruled = (region.state, region.check_overruled, region.reviewed_by)
    reviewer_reads = "Known people." in client.get(url).content.decode()
    client.force_login(founder)
    steps = client.get(reverse("regional:region", args=[region.slug])).context["guide"].steps
    founding.decide(region, admin_user, founding.DECLINE, note="On second thought.")

    assert overruled == (Region.State.CHECKED, "Known people.", admin_user)
    assert reviewer_reads
    assert "Known people." in steps[6].note
    assert founder.pending_toasts.filter(text__contains="Known people.").exists()
    assert region.check_overruled == ""


@pytest.mark.parametrize(("note", "valid"), [("", False), ("Only one school is real.", True)])
def test_declining_a_region_needs_a_note_for_the_founders(note, valid):
    region = _founding_region()

    form = ReviewForm({"note": note}, region=region, action=founding.DECLINE)

    assert form.is_valid() is valid


def test_a_decision_is_recorded_and_the_founders_are_told(admin_user, user):
    region = founding.start_region(user, region=_proposal(), person={})

    founding.decide(region, admin_user, founding.DECLINE, note="Only one school is real.")

    region.refresh_from_db()
    assert (region.state, region.reviewed_by) == (Region.State.DECLINED, admin_user)
    assert (region.review_note, region.is_public) == ("Only one school is real.", False)
    assert user.pending_toasts.filter(text__contains="declined").exists()


@pytest.mark.parametrize(
    ("state", "allowed"),
    [
        (Region.State.FOUNDING, True),
        (Region.State.CHECKED, True),
        (Region.State.ACCREDITED, True),
        (Region.State.DECLINED, False),
    ],
)
def test_elections_run_from_the_start_and_only_a_declined_region_holds_none(state, allowed):
    region = RegionFactory(state=state)

    with contextlib.suppress(service.Refused):
        service.call_election(
            region, kind=Election.Kind.LEAGUE_REP, user=region.created_by, league="junior-soccer"
        )

    assert region.elections.exists() is allowed


@pytest.mark.parametrize(
    ("state", "shown"),
    [
        (Region.State.FOUNDING, False),
        (Region.State.DECLINED, False),
        (Region.State.CHECKED, True),
        (Region.State.ACCREDITED, True),
    ],
)
def test_the_application_waits_for_the_check_and_its_list_says_so(client, state, shown):
    region = RegionFactory(state=state)
    client.force_login(MemberFactory(region=region, founder=Member.Founder.YES).user)

    context = client.get(reverse("regional:application", args=[region.slug])).context

    assert ("email_body" in context, "answers" in context) == (shown, shown)
    assert (context["checklist"][0]["label"], context["checklist"][0]["ok"]) == (
        "Check by a site admin",
        shown,
    )


@pytest.mark.parametrize(
    ("entry", "countries", "by_admin", "refused"),
    [
        ("amber-hills", ["AT"], False, False),
        ("taken-entry", ["AT"], False, True),
        ("taken-entry", ["AT"], True, True),
        ("given-up", ["AT"], False, False),
        # An entry the list has today is an existing region: only a site admin names it ...
        ("austria", ["AT"], False, True),
        ("austria", ["AT"], True, False),
        ("austria", ["AT", "CH"], True, False),
        # ... and never for a region that does not cover the entry's country.
        ("germany", ["AT"], True, True),
        ("global", ["AT"], True, True),
    ],
)
def test_a_region_names_only_a_free_entry_of_the_list_of_regions(
    admin_user, user, entry, countries, by_admin, refused
):
    RegionFactory(listed_as="taken-entry")
    RegionFactory(listed_as="given-up", state=Region.State.DECLINED)
    region = RegionFactory(state=Region.State.FOUNDING)

    form = RegionForm(
        _proposal(listed_as=entry.upper(), countries=countries),
        instance=region,
        user=admin_user if by_admin else user,
    )
    form.fields.pop("token")

    assert ("listed_as" in form.errors) is refused
    assert form.is_valid() is not refused
    if not refused:
        assert form.save().listed_as == entry


def test_founders_keep_the_listed_entry_a_site_admin_gave_their_region(user):
    region = RegionFactory(name="Austria", listed_as="austria")

    form = RegionForm(
        _proposal(name="Austria", listed_as="austria", motivation="New."),
        instance=region,
        user=user,
    )
    form.fields.pop("token")

    assert form.is_valid(), form.errors


def test_a_declined_region_is_not_checked_again_under_an_entry_somebody_took_meanwhile():
    region = _passing_region(listed_as="amber-hills")
    region.state = Region.State.DECLINED
    region.save()
    RegionFactory(listed_as="amber-hills")

    form = ReviewForm({"note": ""}, region=region, action=founding.CHECK)

    assert not form.is_valid()


def test_asking_to_join_makes_nobody_a_founder_until_a_founder_accepts(user):
    region = _founding_region()
    founder = MemberFactory(region=region, founder=Member.Founder.YES).user
    profile = {
        "first_name": "Ada",
        "last_name": "Founder",
        "affiliation": "A school",
        "bio": "",
        "contact": "",
        "contact_public": False,
    }
    member = founding.ensure_member(region, user, profile)

    founding.ask_to_join(member)
    founder_before = region.members.get(user=user).is_founder
    founding.accept_founder(member)

    assert founder_before is False
    assert founder.pending_toasts.filter(text__contains="Ada Founder").exists()
    assert region.members.get(user=user).is_founder


def _person(who: str, state=Region.State.FOUNDING):
    """An account with the part ``who`` names in one region of ``state``, and the region."""
    region = RegionFactory(state=state)
    user = UserFactory(is_superuser=who == "site admin")
    if who in ("founder", "asked to join", "board member"):
        founder = {"founder": Member.Founder.YES, "asked to join": Member.Founder.ASKED}
        member = MemberFactory(
            region=region, user=user, founder=founder.get(who, Member.Founder.NO)
        )
        if who == "board member":
            SeatFactory(member=member)
    elif who == "institution admin":
        InstitutionFactory(region=region, admin=user)
    elif who == "mentor":
        StandInTeamFactory(institution=InstitutionFactory(region=region), mentor=user)
    elif who == "signed out":
        user = AnonymousUser()
    return user, region


@pytest.mark.parametrize(
    ("who", "state", "has_region"),
    [
        ("signed out", Region.State.FOUNDING, False),
        ("nobody", Region.State.FOUNDING, False),
        ("site admin", Region.State.FOUNDING, False),
        ("founder", Region.State.FOUNDING, True),
        ("asked to join", Region.State.FOUNDING, True),
        ("institution admin", Region.State.CHECKED, True),
        ("mentor", Region.State.ACCREDITED, True),
        ("board member", Region.State.ACCREDITED, True),
        # A declined region stays with its founders only.
        ("founder", Region.State.DECLINED, True),
        ("mentor", Region.State.DECLINED, False),
    ],
)
def test_getting_started_shows_until_the_person_has_a_region_in_the_side_menu(
    who, state, has_region
):
    user, region = _person(who, state)

    ways = [way.key for way in founding.getting_started(user)]
    listed = [(found, found.state) for found in founding.your_regions(user)]

    assert listed == ([(region, state)] if has_region else [])
    assert ways == ([] if has_region or who == "site admin" else WAYS)


@pytest.mark.parametrize(
    ("who", "steps", "sees_all"),
    [
        ("founder", [1, 2, 3, 4, 5, 6, 7, 8], True),
        ("board member", [1, 2, 3, 4, 5, 6, 7, 8], True),
        ("institution admin", [3, 4], False),
        ("mentor", [4, 5], False),
        ("asked to join", [], False),
    ],
)
def test_each_person_sees_the_steps_to_the_application_that_are_theirs(who, steps, sees_all):
    user, region = _person(who)

    guide = founding.guide(region, access.standing(region, user))

    assert ([step.number for step in guide.steps], guide.sees_all) == (steps, sees_all)


def test_the_steps_say_what_is_done_and_which_one_is_next():
    region = _founding_region(ready=3, teams=["junior-soccer"])
    founder = MemberFactory(region=region, founder=Member.Founder.YES)
    InstitutionFactory(region=region, admin=founder.user, letter_signed_at=None)
    SeatFactory(member=founder, role="league_rep", league="junior-soccer")

    guide = founding.guide(region, access.standing(region, founder.user))

    assert [(step.state, step.tone) for step in guide.steps] == [
        ("done", "ok"),
        ("1 founder", "ok"),
        ("done", "ok"),
        ("1 of 2", ""),
        ("1 of 2 elected", ""),
        ("after 5", "off"),
        ("needs 4", "off"),
        ("after 6 and 7", "off"),
    ]
    assert ([step.number for step in guide.steps if step.now], guide.done) == ([4], 3)


# ---- a region added with its committee ---------------------------------------------------------


def _add_germany(admin, **changes) -> Region:
    values = {
        "listed_as": "germany",
        "league_keys": ["junior-soccer", "major-soccer-msl"],
        "accredited_on": datetime.date(2019, 5, 4),
        "chair_email": "Chair@Example.org",
        "chair_branch": "junior",
        **changes,
    }
    return existing.add_region(admin, **values)


@pytest.fixture
def _mails_go_out(settings):
    settings.PUBLIC_BASE_URL = "https://scoreboard.example"


@pytest.mark.usefixtures("_mails_go_out")
def test_a_site_admin_adds_a_region_with_its_committee_and_its_chair_is_invited(admin_user):
    region = _add_germany(admin_user)

    invitation = region.invitations.get()
    chair = UserFactory(email="chair@example.org")
    invitations.accept(invitation, chair)
    seat = region.seats.get()

    assert (region.name, region.countries, region.listed_as) == ("Germany", ["DE"], "germany")
    assert (region.state, region.accredited_on) == ("accredited", datetime.date(2019, 5, 4))
    assert (region.added_with_committee, region.is_official) == (True, True)
    assert (invitation.email, invitation.role, invitation.branch) == (
        "chair@example.org",
        "chair",
        "junior",
    )
    assert mail.outbox[-1].to == ["chair@example.org"]
    assert (seat.role, seat.by_hand, access.standing(region, chair).manager) == (
        "chair",
        True,
        True,
    )
    assert not region.members.filter(founder=Member.Founder.YES).exists()


@pytest.mark.usefixtures("_mails_go_out")
@pytest.mark.parametrize(
    ("by_admin", "changes", "said"),
    [
        (False, {}, "Only a site admin"),
        (True, {"listed_as": "amber-hills"}, "Pick a region from the list"),
        (True, {"listed_as": "global"}, "Pick a region from the list"),
        (True, {"listed_as": "austria"}, "Austria is on this site already"),
        (True, {"league_keys": []}, "Pick the leagues"),
        (True, {"league_keys": ["junior-soccer"], "chair_branch": "major"}, "runs no Major"),
    ],
)
def test_a_region_is_not_added(admin_user, user, by_admin, changes, said):
    RegionFactory(listed_as="austria", state=Region.State.FOUNDING)

    with pytest.raises(existing.Refused, match=said):
        _add_germany(admin_user if by_admin else user, **changes)

    assert Region.objects.count() == 1


@pytest.mark.usefixtures("_mails_go_out")
def test_an_invitation_that_does_not_go_out_leaves_no_region(admin_user, monkeypatch):
    monkeypatch.setattr(invitations, "A_DAY", 0)
    form = ExistingRegionForm(
        {
            "listed_as": "germany",
            "leagues": ["junior-soccer"],
            "chair_email": "chair@example.org",
            "chair_branch": "junior",
        }
    )

    assert form.is_valid(), form.errors
    assert form.save(admin_user) is None
    assert form.non_field_errors() == [invitations.LIMIT_REACHED]
    assert not Region.objects.exists()


def test_the_form_offers_the_listed_regions_nobody_has_and_asks_for_a_branch_with_a_league():
    RegionFactory(listed_as="austria")
    RegionFactory(listed_as="slovakia", state=Region.State.DECLINED)
    form = ExistingRegionForm(
        {
            "listed_as": "germany",
            "leagues": ["major-soccer-msl"],
            "chair_email": "chair@example.org",
            "chair_branch": "junior",
        }
    )
    offered = [slug for slug, _name in form.fields["listed_as"].choices]

    assert ("austria" in offered, "slovakia" in offered, "global" in offered) == (
        False,
        True,
        False,
    )
    assert not form.is_valid()
    assert set(form.errors) == {"chair_branch"}
    assert form.fields["accredited_on"].required is False


@pytest.mark.usefixtures("_mails_go_out")
def test_the_pages_of_a_region_without_founders_skip_the_founding_steps(client, admin_user):
    region = _add_germany(admin_user)
    chair = UserFactory(email="chair@example.org")
    invitations.accept(region.invitations.get(), chair)
    standing = access.standing(region, chair)
    client.force_login(chair)

    page = client.get(reverse("regional:region", args=[region.slug]))
    edit = reverse("regional:edit", args=[region.slug])
    form = client.get(edit).context["form"]
    saved = client.post(
        edit,
        {
            "name": "Germany",
            "countries": ["DE"],
            "leagues": ["junior-soccer"],
            "website": "https://robocup.example",
            "listed_as": "germany",
            "token": form["token"].value(),
        },
    )

    assert page.status_code == 200
    assert founding.guide(region, standing) is None
    assert page.context["guide"] is None
    assert not [name for name in ("founders", "asked", "answers") if name in page.context]
    assert b"Steps to the application" not in page.content
    assert b"Ask to join the founders" not in page.content
    assert founding.missing_for_check(region) == []
    assert [section["id"] for section in form.sections] == ["region"]
    assert (saved.status_code, Region.objects.get(pk=region.pk).website) == (
        302,
        "https://robocup.example",
    )
    for name in ("application", "join"):
        assert client.get(reverse(f"regional:{name}", args=[region.slug])).status_code == 404
    assert client.post(reverse("regional:join", args=[region.slug]), {}).status_code == 404
    assert client.get(reverse("regional:committee", args=[region.slug])).status_code == 200
    client.force_login(admin_user)
    assert client.get(reverse("regional:review", args=[region.slug])).context["missing"] == []

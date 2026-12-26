"""The founder path: starting a region, what it needs to be let in, and who may sign off."""

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse

from core.tests.factories import UserFactory
from regional import founding
from regional.forms.founding import SCAN_MAX_BYTES, ReviewForm, ScanForm
from regional.models import Region
from regional.tests.factories import InstitutionFactory, RegionFactory, StandInTeamFactory

pytestmark = pytest.mark.django_db

PROFILE = {
    "name": "Ada Founder",
    "affiliation": "A school",
    "bio": "",
    "contact": "",
    "contact_public": False,
}


def _proposal(**changes) -> dict:
    values = {
        "name": "Alpine Region",
        "countries": ["AT"],
        "leagues": ["junior-soccer"],
        "website": "",
        "previous_contact": "Two national tournaments.",
        "motivation": "Teams travel far.",
        "organizational_affiliation": "A school network.",
        "institutional_support": "Three schools.",
        "participants": "Twelve teams.",
    }
    return {**values, **changes}


def _founding_region(*, ready=0, unconfirmed=0, unsigned=0, team=None) -> Region:
    """A region being founded with this many institutions of each kind; ``team`` is None for
    no team, else whether its institution confirmed it."""
    region = RegionFactory(state=Region.State.FOUNDING)
    InstitutionFactory.create_batch(ready, region=region)
    InstitutionFactory.create_batch(unconfirmed, region=region, confirmed_at=None)
    InstitutionFactory.create_batch(unsigned, region=region, letter_signed_at=None)
    if team is not None:
        extra = {} if team else {"confirmed_at": None}
        StandInTeamFactory(
            institution=InstitutionFactory(region=region, confirmed_at=None), **extra
        )
    return region


@pytest.mark.parametrize("name", ["Start", "Alpine Region"])
def test_a_new_region_gets_an_address_that_is_neither_reserved_nor_taken(user, name):
    RegionFactory(slug="alpine-region")

    region = founding.start_region(user, region=_proposal(name=name), profile=PROFILE)

    assert region.slug not in {*founding.RESERVED_SLUGS, "alpine-region"}
    assert region.members.get(user=user).is_founder


@pytest.mark.parametrize(
    ("changes", "created"),
    [
        ({"name": "alpine region", "countries": ["CH"]}, False),
        ({"name": "Other", "countries": ["AT", "DE"]}, False),
        ({"name": "Other", "countries": ["AT"], "separate": "on"}, True),
        ({"name": "Other", "countries": ["CH"]}, True),
    ],
)
def test_a_second_region_for_the_same_area_starts_only_when_asked_for(
    client, user, changes, created
):
    RegionFactory(name="Alpine Region", countries=["AT"], state=Region.State.FOUNDING)
    client.force_login(user)
    data = {f"profile_{key}": value for key, value in PROFILE.items() if value}

    client.post(reverse("regional:start"), {**_proposal(**changes), **data})

    assert Region.objects.filter(created_by=user).exists() is created


@pytest.mark.parametrize(
    ("setup", "missing"),
    [
        ({"ready": 2, "unconfirmed": 1, "team": True}, 1),
        ({"ready": 2, "unsigned": 1, "team": True}, 1),
        ({"ready": 3}, 1),
        ({"ready": 3, "team": False}, 1),
        ({"ready": 3, "team": True}, 0),
    ],
)
def test_a_region_needs_three_ready_institutions_and_a_confirmed_team(setup, missing):
    assert len(_founding_region(**setup).missing_for_admission()) == missing


@pytest.mark.parametrize(("ready", "valid"), [(2, False), (3, True)])
def test_a_region_is_let_in_only_when_nothing_is_missing(ready, valid):
    region = _founding_region(ready=ready, team=True)

    form = ReviewForm({"note": ""}, region=region, action=founding.LET_IN)

    assert form.is_valid() is valid


@pytest.mark.parametrize(("note", "valid"), [("", False), ("Only one school is real.", True)])
def test_declining_a_region_needs_a_note_for_the_founders(note, valid):
    region = _founding_region()

    form = ReviewForm({"note": note}, region=region, action=founding.DECLINE)

    assert form.is_valid() is valid


def test_a_decision_is_recorded_and_the_founders_are_told(admin_user, user):
    region = founding.start_region(user, region=_proposal(), profile=PROFILE)

    founding.decide(region, admin_user, founding.DECLINE, note="Only one school is real.")

    region.refresh_from_db()
    assert (region.state, region.reviewed_by) == (Region.State.DECLINED, admin_user)
    assert (region.review_note, region.is_public) == ("Only one school is real.", False)
    assert user.pending_toasts.filter(text__contains="declined").exists()


@pytest.mark.parametrize(("own", "confirmed"), [(False, False), (True, True)])
def test_only_its_own_institution_confirms_a_team(client, own, confirmed):
    team = StandInTeamFactory(confirmed_at=None)
    other = InstitutionFactory(region=team.region)
    client.force_login(team.institution.account if own else other.account)

    client.post(reverse("regional:team_confirm", args=[team.region.slug, team.pk]))

    team.refresh_from_db()
    assert bool(team.confirmed_at) is confirmed


def test_signing_a_letter_records_who_signed_and_when():
    institution = InstitutionFactory(letter_signed_at=None)

    founding.sign_letter(institution, institution.account)

    institution.refresh_from_db()
    assert institution.letter_signed_by == institution.account
    assert institution.letter_signed_at is not None


@pytest.mark.parametrize(
    ("name", "content_type", "size", "valid"),
    [
        ("letter.pdf", "application/pdf", 10, True),
        ("letter.exe", "application/pdf", 10, False),
        ("letter.pdf", "text/html", 10, False),
        ("letter.png", "image/png", SCAN_MAX_BYTES + 1, False),
    ],
)
def test_a_scan_must_be_a_small_pdf_or_image(name, content_type, size, valid):
    scan = SimpleUploadedFile(name, b"x" * size, content_type=content_type)

    assert ScanForm({}, {"scan": scan}).is_valid() is valid


def test_asking_to_join_makes_nobody_a_founder_until_a_founder_accepts(user):
    region = _founding_region()
    founder = UserFactory()
    founding.ensure_member(region, founder, {**PROFILE, "founder": "yes"})
    member = founding.ensure_member(region, user, PROFILE)

    founding.ask_to_join(member)
    founder_before = region.members.get(user=user).is_founder
    founding.accept_founder(member)

    assert founder_before is False
    assert founder.pending_toasts.filter(text__contains=PROFILE["name"]).exists()
    assert region.members.get(user=user).is_founder

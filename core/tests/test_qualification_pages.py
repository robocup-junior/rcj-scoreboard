"""The Qualifications page's create and delete forms (#683, ``core.views.qualifications``).
Editing an existing qualification's levels is in ``test_role_rules.py``."""

import pytest

from core.models import PersonQualification, Qualification, RoleRequirement
from core.tests.factories import PersonFactory, RoleFactory
from core.tests.people_views_helpers import _url
from core.tests.qualification_helpers import level_rows

pytestmark = pytest.mark.django_db

Kind = Qualification.Kind


def test_creating_a_qualification_with_levels_stores_them_in_their_order(host_client, tournament):
    rows = level_rows(("", "Bronze", 1), ("", "Gold", 3), ("", "Silver", 2), ("", "", ""))

    response = host_client.post(
        _url("qualification_create", tournament),
        {"name": "Licence", "kind": Kind.LEVELS, "position": 0, **rows},
    )

    assert response.status_code == 302
    licence = tournament.qualifications.get(name="Licence")
    assert (licence.kind, licence.levels, licence.person_field) == (
        Kind.LEVELS,
        ["Bronze", "Silver", "Gold"],
        "",
    )


@pytest.mark.parametrize(
    ("kind", "names", "error"),
    [
        (Kind.LEVELS, ["", ""], "Give at least one level."),
        (Kind.YES_NO, ["Bronze", ""], "Only a qualification with levels has levels."),
    ],
)
def test_levels_that_do_not_fit_the_kind_are_refused(host_client, tournament, kind, names, error):
    rows = level_rows(*(("", name, index) for index, name in enumerate(names, 1)))

    response = host_client.post(
        _url("qualification_create", tournament),
        {"name": "Licence", "kind": kind, "position": 0, **rows},
    )

    assert response.status_code == 400
    assert error in response.context["form"].non_field_errors()
    assert not tournament.qualifications.filter(name="Licence").exists()


@pytest.fixture
def first_aid(tournament):
    """First aid: held by two people, asked for by one role."""
    first_aid = Qualification.objects.create(tournament=tournament, name="First aid")
    for person in PersonFactory.create_batch(2, tournament=tournament):
        PersonQualification.objects.create(person=person, qualification=first_aid, value="yes")
    RoleRequirement.objects.create(
        role=RoleFactory(tournament=tournament), qualification=first_aid, minimum=""
    )
    return first_aid


def test_deleting_a_qualification_warns_then_removes_its_values_and_minimums(
    host_client, tournament, first_aid
):
    url = _url("qualification_delete", tournament, pk=first_aid.pk)
    age = tournament.qualifications.get(person_field=Qualification.PersonField.AGE)
    RoleRequirement.objects.create(
        role=RoleFactory(tournament=tournament), qualification=age, minimum="16"
    )

    page = host_client.get(url)

    assert page.status_code == 200
    assert page.context["confirm_warning"] == (
        "This also deletes the values of 2 person(s) and what 1 role(s) ask for it."
    )

    response = host_client.post(url)

    assert response.status_code == 302
    assert not Qualification.objects.filter(pk=first_aid.pk).exists()
    assert not PersonQualification.objects.filter(qualification_id=first_aid.pk).exists()
    # Only First aid's minimums go: the role asking for an age keeps it.
    assert list(RoleRequirement.objects.values_list("qualification_id", "minimum")) == [
        (age.pk, "16")
    ]


def test_a_builtin_qualification_has_no_delete_page(host_client, tournament):
    age = tournament.qualifications.get(person_field=Qualification.PersonField.AGE)

    assert host_client.get(_url("qualification_delete", tournament, pk=age.pk)).status_code == 404
    assert host_client.post(_url("qualification_delete", tournament, pk=age.pk)).status_code == 404
    assert Qualification.objects.filter(pk=age.pk).exists()

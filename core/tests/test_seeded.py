"""``core.seeded``: the key a row added to a seeded list gets."""

import pytest

from core.fields.types import add_type
from core.teams.contact_kinds import add_kind

pytestmark = pytest.mark.django_db


def test_an_added_row_gets_a_free_key_that_fits_the_column(tournament):
    long = "Parent or guardian of one of the team members"  # 45 characters; a key has 40
    kinds = [add_kind(tournament, name) for name in (long, f"{long}!", "コーチ")]
    assert [kind.key for kind in kinds] == [
        "parent_or_guardian_of_one_of_the_team_me",
        "parent_or_guardian_of_one_of_the_team__2",
        "kind",
    ]
    assert [kind.order for kind in kinds] == [20, 30, 40]
    # "other" is a type without a row, so a type with a similar name must not take its code.
    assert add_type(tournament, "Other!").code == "other-2"

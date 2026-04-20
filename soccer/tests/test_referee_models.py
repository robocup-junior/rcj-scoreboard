"""Unit tests for the Referee family of soccer models."""

import pytest
from django.core.exceptions import ValidationError

from core.tests.factories import TournamentFactory
from soccer.models import Referee

# ---------------------------------------------------------------------------
# Referee
# ---------------------------------------------------------------------------


@pytest.mark.django_db
def test_referee_create_minimal():
    from soccer.tests.factories import RefereeFactory

    t = TournamentFactory()
    ref = RefereeFactory(tournament=t, first_name="Ada", last_name="Lovelace")
    ref.full_clean()
    ref.save()
    assert ref.pk is not None
    assert ref.active is True
    assert ref.position is None
    assert ref.notes == ""


@pytest.mark.django_db
def test_referee_str_is_last_comma_first():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory(first_name="Ada", last_name="Lovelace")
    assert str(ref) == "Lovelace, Ada"


@pytest.mark.django_db
def test_referee_notes_max_length_1000_enforced_by_full_clean():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory.build(notes="x" * 1001, tournament=TournamentFactory())
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert "notes" in exc.value.error_dict


@pytest.mark.django_db
def test_referee_notes_max_length_1000_allows_exactly_1000():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory.build(notes="x" * 1000, tournament=TournamentFactory())
    ref.full_clean()  # must not raise


@pytest.mark.django_db
def test_referee_position_must_be_at_least_1():
    from soccer.tests.factories import RefereeFactory

    ref = RefereeFactory.build(position=0, tournament=TournamentFactory())
    with pytest.raises(ValidationError) as exc:
        ref.full_clean()
    assert "position" in exc.value.error_dict


@pytest.mark.django_db
def test_referee_default_ordering_position_nulls_last():
    """Default ordering: position ascending with NULLs last, then
    last_name, first_name, id. Tests stable cross-backend behavior via
    F().asc(nulls_last=True)."""
    from soccer.tests.factories import RefereeFactory

    t = TournamentFactory()
    a = RefereeFactory(tournament=t, position=None, last_name="Bravo", first_name="Z")
    b = RefereeFactory(tournament=t, position=1, last_name="Charlie", first_name="Y")
    c = RefereeFactory(tournament=t, position=None, last_name="Alpha", first_name="X")
    d = RefereeFactory(tournament=t, position=2, last_name="Delta", first_name="W")

    ordered = list(Referee.objects.filter(tournament=t))
    # position=1 first, then position=2, then NULLs ordered by last_name
    assert ordered == [b, d, c, a]

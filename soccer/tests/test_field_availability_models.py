import pytest
from django.db import IntegrityError

from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory

pytestmark = pytest.mark.django_db


def test_db_rejects_window_ending_at_its_start():
    window = FieldAvailabilityFactory()
    with pytest.raises(IntegrityError):
        FieldAvailability.objects.filter(pk=window.pk).update(ends_at=window.starts_at)

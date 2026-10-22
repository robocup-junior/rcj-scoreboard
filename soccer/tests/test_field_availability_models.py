import datetime

import pytest
from django.db import IntegrityError

from core.tests.factories import FieldFactory
from soccer.models import FieldAvailability
from soccer.tests.factories import FieldAvailabilityFactory

pytestmark = pytest.mark.django_db


def test_db_rejects_window_ending_at_its_start():
    window = FieldAvailabilityFactory()
    with pytest.raises(IntegrityError):
        FieldAvailability.objects.filter(pk=window.pk).update(ends_at=window.starts_at)


def test_several_windows_per_day_cascade_with_field():
    field = FieldFactory()
    FieldAvailabilityFactory(field=field)
    FieldAvailabilityFactory(field=field, starts_at=datetime.time(14), ends_at=datetime.time(18))
    assert field.availability.count() == 2
    field.delete()
    assert not FieldAvailability.objects.exists()

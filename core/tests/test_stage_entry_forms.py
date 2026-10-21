"""StageEntryForm."""

import pytest

from core.forms.tournament import StageEntryForm

pytestmark = pytest.mark.django_db


def test_requires_stage_kwarg():
    with pytest.raises(TypeError, match="requires stage="):
        StageEntryForm()

"""Inspection checklists as data (P-S11a): copied from the site library with its keys, and a
version row only when the content changed."""

import pytest

from inspection.checklists import seed_checklist

pytestmark = pytest.mark.django_db


def test_a_version_is_immutable(tournament):
    version = seed_checklist(tournament, "vision").current_version()
    version.content_hash = "x"
    with pytest.raises(ValueError, match="immutable"):
        version.save()

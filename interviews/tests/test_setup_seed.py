"""The interviews demo seed: what it creates, run twice, and its refusals."""

import io

import pytest
from django.core.management import CommandError, call_command

from tests.helpers import change

pytestmark = pytest.mark.django_db


def _seed(tournament):
    call_command("seed_interviews_demo", slug=tournament.slug, force=True, stdout=io.StringIO())


def test_seed_refuses_an_archived_tournament(tournament):
    change(tournament, is_archived=True)
    with pytest.raises(CommandError, match="archived"):
        _seed(tournament)

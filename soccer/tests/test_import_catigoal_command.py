import io

import pytest
from django.core.management import call_command

from core.tests.factories import UserFactory
from soccer.models import Match
from soccer.tests.catigoal_fixtures import fake_fetch

pytestmark = pytest.mark.django_db

FETCH = "soccer.management.commands.import_catigoal.fetch_feed"


@pytest.fixture(autouse=True)
def setup(monkeypatch):
    monkeypatch.setattr(FETCH, fake_fetch)
    UserFactory(email="importer@example.test")


def _run(slug, **options):
    out = io.StringIO()
    options = {"region": "germany", "actor_email": "importer@example.test", **options}
    call_command("import_catigoal", slug, stdout=out, **options)
    return out.getvalue()


def test_import_commits():
    _run("RCJE26")
    assert Match.objects.filter(stage__league__tournament__slug="rcje26").count() == 140

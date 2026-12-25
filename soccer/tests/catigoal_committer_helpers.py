"""Helpers shared between tests, moved out of ``test_catigoal_committer``."""

import pytest

from core.tests.factories import UserFactory
from soccer.catigoal import service
from soccer.catigoal.plan import ImportParams
from soccer.tests.catigoal_fixtures import feed

REPUBLISHED = "2099-01-01T10:00:00"


@pytest.fixture
def actor():
    return UserFactory()


def _import(actor, slug, fixture=None, **params):
    """Import ``fixture`` (default: the cached feed) into the current DB."""
    params = ImportParams(
        **{
            "region_slug": "germany",
            "default_country": "BR",
            "replace_imported": True,
            **params,
        }
    )
    return service.run(fixture or feed(slug), params, actor=actor)


def _republish(number, stamp=REPUBLISHED, **fields):
    """A matches-payload edit that re-publishes feed row ``number`` (stamped ``stamp``) with
    ``fields``."""

    def edit(payload):
        for row in payload["matches"]:
            if row["number"] == number:
                row.update(fields, last_published=stamp)

    return edit

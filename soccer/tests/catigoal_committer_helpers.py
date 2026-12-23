"""Helpers shared between tests, moved out of ``test_catigoal_committer``."""

import pytest

from core.tests.factories import UserFactory
from soccer.catigoal.committer import commit_plan
from soccer.catigoal.params import ImportParams
from soccer.catigoal.planner import build_plan
from soccer.catigoal.snapshot import load_snapshot
from soccer.tests.catigoal_fixtures import feed

REPUBLISHED = "2099-01-01T10:00:00"


@pytest.fixture
def actor():
    return UserFactory()


def _import(actor, slug, fixture=None, **params):
    """Plan ``fixture`` (default: the cached feed) against the current DB and commit it."""
    params = ImportParams(
        **{"region_slug": "germany", "slug": slug, "default_country": "BR", **params}
    )
    plan = build_plan(fixture or feed(slug), params, load_snapshot(slug))
    return commit_plan(plan, params, actor=actor)


def _republish(number, stamp=REPUBLISHED, **fields):
    """A matches-payload edit that re-publishes feed row ``number`` (stamped ``stamp``) with
    ``fields``."""

    def edit(payload):
        for row in payload["matches"]:
            if row["number"] == number:
                row.update(fields, last_published=stamp)

    return edit

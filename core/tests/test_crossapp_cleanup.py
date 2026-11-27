"""Regressions from the cross-app refactor audit: reviewer nav for OnStage, the league picker's
setup note, the "Remind reviewers" scope, non-ASCII digits in ids, and the system mail text."""

from importlib import import_module

import pytest
from django.db import connection
from django.db.migrations.executor import MigrationExecutor
from django.test import RequestFactory
from django.urls import resolve, reverse

from core.mail.compose_views import _limit_reviews
from core.mail.models import MailTemplate
from core.models import League
from core.tests.factories import LeagueFactory, TournamentFactory
from core.views.league import _setup_summary
from core.web.context_processors import nav
from core.web.saved_filters import leagues_cleaner
from documents.tests.factories import DocumentFactory, ReviewerFactory

pytestmark = pytest.mark.django_db


def test_an_onstage_only_reviewer_gets_my_reviews_in_the_nav():
    tournament = TournamentFactory(is_public=False)
    league = LeagueFactory(tournament=tournament, league_type=League.Type.ONSTAGE)
    user = ReviewerFactory(league=league).user
    path = reverse("tournament:dashboard", kwargs={"slug": tournament.slug})
    request = RequestFactory().get(path)
    request.user = user
    request.resolver_match = resolve(path)
    assert nav(request)["nav_my_reviews_url"] == reverse(
        "documents:my_reviews", kwargs={"slug": tournament.slug}
    )


def test_the_league_setup_note_counts_documents():
    league = LeagueFactory()
    DocumentFactory(league=league, name="A")
    DocumentFactory(league=league, name="B")
    assert any("2 documents" in part for part in _setup_summary(league))


class _View:
    def __init__(self, leagues):
        self._leagues = leagues

    def mail_leagues(self):
        return League.objects.filter(pk__in=[lg.pk for lg in self._leagues])


def test_remind_reviewers_without_a_league_means_the_callers_own_leagues():
    mine, theirs = LeagueFactory(), LeagueFactory()
    rule = {"reviews": {"leagues": [], "item": ""}}
    _limit_reviews(_View([mine]), rule)
    assert rule["reviews"]["leagues"] == [mine.pk]
    rule = {"reviews": {"leagues": [theirs.pk], "item": ""}}
    _limit_reviews(_View([mine]), rule)
    assert rule["reviews"]["leagues"] == []


def test_a_non_ascii_digit_is_not_a_league_id():
    tournament = TournamentFactory()
    league = LeagueFactory(tournament=tournament)
    clean = leagues_cleaner(tournament)
    assert clean("²") is None
    assert clean(f"²,{league.pk}") == [league]


def _apply_0074():
    migration = import_module("core.migrations.0074_system_mail_template_drop_surveys")
    apps = (
        MigrationExecutor(connection)
        .loader.project_state([("core", "0074_system_mail_template_drop_surveys")])
        .apps
    )
    migration.Migration.operations[0].code(apps, None)


@pytest.mark.sweep  # a migration test (conftest.py marks only test_migration_* files)
def test_the_system_mail_text_loses_surveys_only_where_it_is_still_the_default():
    migration = import_module("core.migrations.0074_system_mail_template_drop_surveys")
    stale = MailTemplate.objects.create(
        name="stale", subject="s", is_system=True, html_body=f"<p>Hi</p>{migration.OLD}"
    )
    edited = MailTemplate.objects.create(
        name="edited", subject="s", is_system=True, html_body="<p>my own words, surveys</p>"
    )
    _apply_0074()
    stale.refresh_from_db()
    edited.refresh_from_db()
    assert stale.html_body == f"<p>Hi</p>{migration.NEW}"
    assert "surveys" not in stale.html_body
    assert edited.html_body == "<p>my own words, surveys</p>"

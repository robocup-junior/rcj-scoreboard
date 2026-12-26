"""R52 and R54: the hand-in deadline is asked for when documents are set up, and the deadline field
has shortcut buttons."""

import datetime
from zoneinfo import ZoneInfo

import pytest

from core.tests.factories import LeagueFactory, TournamentFactory
from documents.models import Document
from documents.tests.factories import seed_standard

pytestmark = pytest.mark.django_db

BERLIN = ZoneInfo("Europe/Berlin")


@pytest.fixture
def tournament():
    return TournamentFactory(
        timezone="Europe/Berlin",
        start_date=datetime.date(2027, 3, 29),  # the clocks change on 28 March 2027
        end_date=datetime.date(2027, 3, 31),
    )


def test_a_hand_in_message_names_the_earliest_open_deadline_with_the_teams_extensions(tournament):
    from django.utils import timezone

    from core.mail.views import _build_variables
    from core.tests.factories import TeamFactory
    from documents.deadlines import deadline_text, team_deadline_text, team_deadline_texts
    from documents.models import Submission
    from documents.tests.factories import DocumentFactory

    league = LeagueFactory(tournament=tournament, league_type="soccer")
    team = TeamFactory(league=league)
    day = datetime.datetime(2027, 3, 30, 12, 0, tzinfo=datetime.UTC)
    early = DocumentFactory(
        league=league, name="Early", requirement="required", default_deadline=day
    )
    later = day + datetime.timedelta(days=5)
    DocumentFactory(
        league=league,
        name="Late",
        requirement="required",
        default_deadline=later,
        deadline_zone="aoe",
    )

    def deadline(texts=None):
        return _build_variables(team, tournament, texts=texts)["deadline"]

    assert deadline() == deadline_text(day, "", tournament)
    # The team's own extension counts: the extended document is now the later one.
    extended = later + datetime.timedelta(days=1)
    row = Submission.objects.create(team=team, document=early, deadline=extended)
    assert deadline() == deadline_text(later, "aoe", tournament)
    # A document the team handed in is no longer asked for.
    row.submitted_at = day
    row.save()
    assert deadline() == deadline_text(later, "aoe", tournament)
    # Only worked out when a text uses it.
    assert deadline(("Hi ${team_name}",)) == ""
    assert deadline(("due ${deadline}",)) == deadline_text(later, "aoe", tournament)

    other = LeagueFactory(tournament=tournament, league_type="soccer", abbrev="TD2")
    seed_standard(other)
    configs = list(Document.objects.filter(league=other).on())
    assert len(configs) >= 2
    first, second = configs[0], configs[1]
    soon = timezone.now() + datetime.timedelta(days=2)
    later = timezone.now() + datetime.timedelta(days=9)
    for config in configs:
        config.default_deadline = later
        config.save()
    first.default_deadline = soon
    first.save()
    alpha, bravo, charlie = (TeamFactory(league=other, name=n) for n in ("A", "B", "C"))
    # Alpha handed the earliest one in: its deadline no longer counts.
    done = Submission.objects.create(team=alpha, document=first, submitted_at=timezone.now())
    done.record_version()
    # Bravo has an extension on the second document, earlier than the league's.
    extension = timezone.now() + datetime.timedelta(days=1)
    Submission.objects.create(team=bravo, document=second, deadline=extension)

    texts = team_deadline_texts([alpha, bravo, charlie], tournament)

    assert texts[alpha.pk] == deadline_text(later, second.deadline_zone, tournament)
    assert texts[bravo.pk] == deadline_text(extension, second.deadline_zone, tournament)
    assert texts[charlie.pk] == deadline_text(soon, first.deadline_zone, tournament)
    assert team_deadline_text(charlie, tournament) == texts[charlie.pk]

"""The committee's decision on a result that the site refused (the card on the match page)."""

import pytest
from auditlog.models import LogEntry
from django.db.models import F
from django.urls import reverse

from core.models import PendingToast
from core.tests.factories import StageFactory, TeamFactory
from soccer.models import KeptResult, Match
from soccer.services import kept_results
from soccer.tests.factories import MatchFactory, SoccerStageConfigFactory, report_match
from soccer.tests.referee_api_helpers import make_submit, mint_scorer_token
from tests.audit_guard import unlogged_writes

pytestmark = pytest.mark.django_db


@pytest.fixture
def knockout(league):
    stage = StageFactory(league=league, stage_type="single_elim", order=2)
    SoccerStageConfigFactory(stage=stage, se_bracket_size=4)
    return stage


@pytest.fixture
def semi(knockout):
    return MatchFactory(stage=knockout)


@pytest.fixture
def final(knockout, semi):
    return MatchFactory(stage=knockout, home_team=None, home_placeholder=f"Winner of {semi.code}")


@pytest.fixture
def refused(client):
    """``refused(match, home, away)``: what a phone sent that had read an older version."""

    def send(match, home=3, away=1, minted=None, **fields):
        minted = minted or mint_scorer_token(match)
        body = {"home_goals": home, "away_goals": away, "version": match.version + 50, **fields}
        assert make_submit(client, match, minted)(**body).json()["kept"]
        return KeptResult.objects.latest("pk")

    return send


@pytest.fixture
def decide(client_for):
    def post(kept, action, version=None):
        kept.match.refresh_from_db()
        url = reverse(
            "soccer:match_kept_result",
            args=[kept.match.stage.league.tournament.slug, kept.match.number],
        )
        data = {
            "item": kept.pk,
            "action": action,
            "version": kept.match.version if version is None else version,
        }
        resp = client_for("soccer.committee").post(url, data, follow=True)
        kept.refresh_from_db()
        kept.match.refresh_from_db()
        return resp

    return post


@pytest.mark.parametrize("saved", [None, "completed", "forfeited"])
def test_using_the_sent_result(refused, decide, semi, final, saved):
    if saved == "completed":
        report_match(semi, 0, 1)
    if saved == "forfeited":
        report_match(semi, status="forfeited", home_points=0, away_points=3)
    kept = refused(semi, comment="Robot 2 smoked", home_confirmed=True)
    resp = decide(kept, "use")
    assert resp.status_code == 200
    match = kept.match
    assert (match.status, match.home_goals, match.away_goals) == ("completed", 3, 1)
    assert (match.comment, match.home_confirmed) == ("Robot 2 smoked", True)
    assert match.reported_by_id == kept.sent_by_id
    final.refresh_from_db()
    assert final.home_team_id == semi.home_team_id
    assert (kept.state, kept.decided_by) == ("used", resp.wsgi_request.user)
    for row in (match, kept):
        entry = LogEntry.objects.get_for_object(row).latest("pk")
        assert entry.actor == resp.wsgi_request.user


def test_who_entered_the_replaced_result_is_told(refused, decide, semi):
    before = report_match(semi, 0, 1).reported_by
    resp = decide(refused(semi), "use")
    toast = PendingToast.objects.get()
    assert toast.recipient == before
    assert f"{resp.wsgi_request.user.email} replaced your result of match {semi.code}" in toast.text
    assert "(0:1) with 3:1" in toast.text


def test_the_same_score_entered_by_hand_settles_it(refused, decide, semi, client_for):
    kept, other = refused(semi), refused(semi, 4, 1)
    client = client_for("soccer.committee")
    data = {"version": semi.version, "status": "completed", "home_goals": 3, "away_goals": 1}
    url = reverse("soccer:match_edit", args=[semi.stage.league.tournament.slug, semi.number])
    client.post(url, data)
    kept.refresh_from_db()
    other.refresh_from_db()
    assert (kept.state, other.state) == ("same", "waiting")
    page = client.get(url).content.decode()
    assert page.count("Use the sent result") == 1 and "Same score as the saved result" in page
    assert decide(kept, "use").status_code == 409


def test_keeping_the_saved_result(refused, decide, semi):
    report_match(semi, 2, 0)
    kept = refused(semi)
    decide(kept, "bogus")
    assert kept.state == "waiting"
    decide(kept, "keep")
    assert (kept.state, kept.match.home_goals, kept.match.away_goals) == ("set_aside", 2, 0)
    assert decide(kept, "use").status_code == 409  # somebody decided already
    assert kept.match.home_goals == 2


def test_a_decision_on_an_older_page_is_refused(refused, decide, semi, client_for):
    minted = mint_scorer_token(semi)
    kept = refused(semi, minted=minted)
    seen = semi.version
    with unlogged_writes("stands in for another editor"):
        Match.objects.filter(pk=semi.pk).update(version=F("version") + 1)
    for action in ("use", "keep"):
        assert decide(kept, action, version=seen).status_code == 409
        assert (kept.state, kept.match.status) == ("waiting", "scheduled")
    # The referee has sent another one since.
    newer = refused(semi, 4, 1, minted=minted, idempotency_key="k2")
    assert decide(kept, "use").status_code == 409
    page = decide(newer, "use").content.decode()
    assert "Sent earlier" in page and newer.match.home_goals == 4


def test_a_result_that_cannot_be_used(refused, decide, semi, final, league):
    page_says = {}

    def refuses(name, kept):
        before = kept.match.status, kept.match.home_goals
        page_says[name] = decide(kept, "use").content.decode()
        assert kept.state == "waiting"
        assert (kept.match.status, kept.match.home_goals) == before
        assert "Use the sent result" not in page_says[name]

    refuses("draw", refused(semi, 2, 2))
    assert "A knockout match needs a winner" in page_says["draw"]

    # The final was played with the winner of the saved result.
    report_match(semi, 0, 1)
    final.home_team = semi.away_team
    report_match(final, 1, 0)
    refuses("played", refused(semi))
    assert f"another team on to {final.code}" in page_says["played"]
    kept = refused(semi, 0, 5)  # the same winner: the final stays as it is
    decide(kept, "use")
    assert (kept.state, kept.match.away_goals) == ("used", 5)

    # Whose goals are they?
    other = MatchFactory(stage=semi.stage)
    kept = refused(other)
    other.home_team = TeamFactory(league=league)
    other.save()
    kept.match.refresh_from_db()
    refuses("teams", kept)
    assert "cannot tell which team has which goals" in page_says["teams"]

    cancelled = MatchFactory(stage=semi.stage, status=Match.Status.CANCELLED)
    kept = refused(cancelled)
    refuses("cancelled", kept)
    decide(kept, "keep")
    assert kept.state == "set_aside"


@pytest.mark.parametrize("swap", ["before_it_came", "after_it_came"])
def test_the_same_digits_for_swapped_sides_still_ask(refused, decide, semi, client_for, swap):
    home, away = semi.home_team, semi.away_team
    minted = mint_scorer_token(semi)

    def swap_sides():
        semi.home_team, semi.away_team = away, home
        semi.save()

    if swap == "before_it_came":
        swap_sides()
    kept = refused(semi, minted=minted)
    if swap == "after_it_came":
        swap_sides()
    client = client_for("soccer.committee")
    url = reverse("soccer:match_edit", args=[semi.stage.league.tournament.slug, semi.number])
    semi.refresh_from_db()
    data = {"version": semi.version, "status": "completed", "home_goals": 3, "away_goals": 1}
    client.post(url, data)
    kept.refresh_from_db()
    assert (kept.state, kept.match.home_goals) == ("waiting", 3)
    assert kept_results.waiting(semi.stage.league.tournament) == [kept]
    todos = reverse("tournament:dashboard", args=[semi.stage.league.tournament.slug])
    assert "The match had other teams or sides then." in client.get(todos).content.decode()
    page = client.get(url).content.decode()
    assert "Keep the saved result" in page and "Same score as the saved result" not in page


def test_a_deleted_team_does_not_hand_its_goals_to_the_replacement(refused, decide, semi, league):
    kept = refused(semi)
    replaced = semi.home_team
    semi.home_team = TeamFactory(league=league)
    semi.save()
    replaced.delete()
    page = decide(kept, "use").content.decode()
    assert "cannot tell which team has which goals" in page and "Use the sent result" not in page
    assert (kept.state, kept.match.status) == ("waiting", "scheduled")


def test_a_team_that_comes_back_was_not_replaced(refused, decide, semi):
    """An earlier match is reopened and entered again with the same winner."""
    kept = refused(semi)
    team = semi.home_team
    for side in (None, team):
        semi.home_team = side
        semi.home_placeholder = "" if side else "Winner of QF1"
        semi.save()
    decide(kept, "use")
    assert (kept.state, kept.match.home_goals) == ("used", 3)


def test_a_cancelled_later_match_is_not_to_be_reopened(refused, decide, semi, final, client_for):
    final.status = Match.Status.CANCELLED
    final.save()
    kept = refused(semi)
    page = decide(kept, "use").content.decode()
    assert f"{final.code} is cancelled and cannot be reopened" in page
    assert "Reopen it first" not in page and "Use the sent result" not in page
    # What the page advises works: the score is saved, and the cancelled match stays.
    url = reverse("soccer:match_edit", args=[semi.stage.league.tournament.slug, semi.number])
    data = {"version": semi.version, "status": "completed", "home_goals": 3, "away_goals": 1}
    client_for("soccer.committee").post(url, data)
    kept.refresh_from_db()
    final.refresh_from_db()
    assert (kept.state, final.status, final.home_team_id) == ("same", "cancelled", None)


def test_deleting_all_matches_says_what_still_waits(refused, semi, host_client):
    url = reverse(
        "tournament:stage_unfreeze",
        args=[semi.stage.league.tournament.slug, semi.stage.league.abbrev, semi.stage.pk],
    )
    assert "for a decision" not in host_client.get(url).content.decode()
    minted = mint_scorer_token(semi)
    kept = refused(semi, minted=minted)
    assert "1 sent result still waits for a decision" in host_client.get(url).content.decode()
    minted[0].delete()  # the link alone goes: the result stays, and that is logged
    kept.refresh_from_db()
    assert kept.token_id is None
    refused(semi, 4, 1)
    host_client.post(url)  # the audit guard checks that what goes with the match is logged
    assert not KeptResult.objects.exists()

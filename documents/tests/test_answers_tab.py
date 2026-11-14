"""The Answers tab: the votes of each choice question and each team's answers, from the newest
submitted version, in a card per document."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, add_staff
from documents.models import Submission
from documents.tests.factories import DocumentFactory, ReviewerFactory

pytestmark = pytest.mark.django_db

OPTIONS = [{"key": "a", "label": "Alpha"}, {"key": "b", "label": "Beta"}]
WHY = {"question_id": "why", "type": "input", "title": "Why?", "required": False}


def _choice(qid, title, *, max_choices=1):
    return {
        "question_id": qid,
        "type": "choice",
        "title": title,
        "required": False,
        "options": OPTIONS,
        "max_choices": max_choices,
    }


def _block(block_id, title, *questions):
    return {"block_id": block_id, "title": title, "questions": list(questions)}


def _url(tournament, **query):
    url = reverse("documents:answers", kwargs={"slug": tournament.slug})
    return url + ("?" + "&".join(f"{k}={v}" for k, v in query.items()) if query else "")


def _submit(team, document, answers):
    submission = Submission.objects.create(
        team=team, document=document, answers=answers, submitted_at=timezone.now()
    )
    submission.record_version()
    return submission


@pytest.fixture
def soccer(tournament):
    return LeagueFactory(tournament=tournament, abbrev="SE", league_type="soccer")


@pytest.fixture
def award(soccer):
    return DocumentFactory(
        league=soccer,
        name="Award vote",
        blocks=[
            _block("b1", "Voting", _choice("pick", "Whom do you vote for?"), WHY),
            _block("b2", "Feedback", _choice("mood", "How was it?")),
        ],
    )


def _sections(page):
    return [
        (card["config"].name, s["block"], s["question"]["title"])
        for card in page.context["cards"]
        for s in card["sections"]
    ]


def test_the_tab_follows_ranking_and_is_linked_from_the_other_tabs(
    client, tournament, host, soccer
):
    ranking = client.get(reverse("documents:ranking", kwargs={"slug": tournament.slug}))
    assert [t["label"] for t in ranking.context["tabs"]] == [
        "Documents",
        "Status",
        "Reviewers",
        "Ranking",
        "Answers",
        "Templates",
    ]
    assert _url(tournament) in ranking.content.decode()


def test_the_votes_are_counted_and_the_whys_listed(client, tournament, host, soccer, award):
    _submit(TeamFactory(league=soccer, name="One"), award, {"pick": ["a"], "why": "<p>Kind</p>"})
    _submit(TeamFactory(league=soccer, name="Two"), award, {"pick": ["a"]})
    _submit(TeamFactory(league=soccer, name="Three"), award, {"pick": ["b"]})
    TeamFactory(league=soccer, name="Silent")
    page = client.get(_url(tournament))
    assert page.status_code == 200
    card = page.context["cards"][0]
    first = card["sections"][0]
    assert [(r["label"], r["votes"]) for r in first["rows"]] == [("Alpha", 2), ("Beta", 1)]
    assert [v["team"].name for v in first["voters"]] == ["One", "Three", "Two"]
    assert card["voted"] == 3 and card["reached"] == 4
    html = page.content.decode()
    assert "<p>Kind</p>" in html and "Voting" in html and "Whom do you vote for?" in html
    assert 'data-sortable id="answers-' in html and 'data-sort-value="2"' in html


def test_only_submitted_versions_count(client, tournament, host, soccer, award):
    # Never submitted: a draft is not a vote.
    Submission.objects.create(
        team=TeamFactory(league=soccer, name="Draft"), document=award, answers={"pick": ["a"]}
    )
    # Submitted "a", then changed the draft to "b" without submitting again.
    changed = _submit(TeamFactory(league=soccer, name="Changed"), award, {"pick": ["a"]})
    changed.answers = {"pick": ["b"]}
    changed.save()
    card = client.get(_url(tournament)).context["cards"][0]
    assert [(r["label"], r["votes"]) for r in card["sections"][0]["rows"]] == [("Alpha", 1)]
    assert card["voted"] == 1


def test_multiple_picks_and_a_removed_option_are_tallied(client, tournament, host, soccer):
    document = DocumentFactory(
        league=soccer,
        name="Many",
        blocks=[_block("b", "Block", _choice("q", "Pick some", max_choices=2))],
    )
    _submit(TeamFactory(league=soccer), document, {"q": ["a", "b"]})
    _submit(TeamFactory(league=soccer), document, {"q": ["a", "gone"]})
    rows = client.get(_url(tournament)).context["cards"][0]["sections"][0]["rows"]
    assert [(r["label"], r["votes"]) for r in rows] == [
        ("Alpha", 2),
        ("Beta", 1),
        ("(an option that was removed)", 1),
    ]


def test_documents_without_a_choice_question_do_not_appear(client, tournament, host, soccer, award):
    DocumentFactory(
        league=soccer,
        name="Plain",
        blocks=[_block("b", "Notes", {"question_id": "n", "type": "input", "title": "Notes"})],
    )
    DocumentFactory(league=soccer, name="Empty", blocks=[])
    page = client.get(_url(tournament))
    assert [c["config"].name for c in page.context["cards"]] == ["Award vote"]


def test_an_empty_state_when_no_document_has_a_choice_question(client, tournament, host, soccer):
    DocumentFactory(league=soccer, name="Plain", blocks=[])
    page = client.get(_url(tournament))
    assert page.context["cards"] == []
    assert "No document has a choice question yet" in page.content.decode()


def test_the_block_filter_hides_the_other_blocks(client, tournament, host, soccer, award):
    page = client.get(_url(tournament, block="Feedback"))
    assert _sections(page) == [("Award vote", "Feedback", "How was it?")]
    assert "Whom do you vote for?" not in page.content.decode()


def test_a_document_with_no_matching_block_disappears(client, tournament, host, soccer, award):
    DocumentFactory(
        league=soccer, name="Other", blocks=[_block("o", "Elsewhere", _choice("z", "Pick"))]
    )
    page = client.get(_url(tournament, block="Feedback"))
    assert [c["config"].pk for c in page.context["cards"]] == [award.pk]
    assert "1 of 2 documents" in page.content.decode()


def test_the_question_search_and_the_document_filter(client, tournament, host, soccer, award):
    DocumentFactory(
        league=soccer, name="Other", blocks=[_block("o", "Elsewhere", _choice("z", "Pick"))]
    )
    assert _sections(client.get(_url(tournament, q="whom"))) == [
        ("Award vote", "Voting", "Whom do you vote for?")
    ]
    page = client.get(_url(tournament, document="Other"))
    assert [c["config"].name for c in page.context["cards"]] == ["Other"]
    nothing = client.get(_url(tournament, q="zzz"))
    assert nothing.context["cards"] == []
    assert "No choice questions match these filters" in nothing.content.decode()


def test_cards_are_ordered_by_league_then_document_and_the_league_filter_works(
    client, tournament, host, soccer
):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue", order=0)
    soccer.order = 1
    soccer.save()
    for league, name in ((soccer, "B doc"), (soccer, "A doc"), (rescue, "Z doc")):
        DocumentFactory(league=league, name=name, blocks=[_block("b", "Blk", _choice("q", "Q"))])
    cards = client.get(_url(tournament)).context["cards"]
    assert [(c["config"].league.abbrev, c["config"].name) for c in cards] == [
        ("RL", "Z doc"),
        ("SE", "A doc"),
        ("SE", "B doc"),
    ]
    only = client.get(_url(tournament, league=soccer.pk)).context["cards"]
    assert {c["config"].league.abbrev for c in only} == {"SE"}


def test_a_reviewer_who_only_reviews_is_refused(client, tournament, soccer, award):
    client.force_login(ReviewerFactory(league=soccer).user)
    assert client.get(_url(tournament)).status_code == 403


def test_a_league_committee_sees_only_its_own_leagues(client, tournament, soccer, award):
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    DocumentFactory(league=rescue, name="Rescue vote", blocks=[_block("b", "B", _choice("q", "Q"))])
    client.force_login(add_staff(tournament, "soccer.committee"))
    page = client.get(_url(tournament))
    assert [c["config"].name for c in page.context["cards"]] == ["Award vote"]


def test_an_off_document_is_left_out(client, tournament, host, soccer, award):
    _submit(TeamFactory(league=soccer, name="One"), award, {"pick": ["a"]})
    assert len(client.get(_url(tournament)).context["cards"]) == 1
    award.requirement = "off"
    award.save()
    assert client.get(_url(tournament)).context["cards"] == []

"""The Answers tab: the votes of each choice question and each team's answers, from the newest
submitted version, in a card per document."""

import pytest
from django.urls import reverse
from django.utils import timezone

from core.tests.factories import LeagueFactory, TeamFactory, add_staff
from documents.models import Submission
from documents.tests.factories import DocumentFactory, SubmissionFactory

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
    return SubmissionFactory(
        team=team, document=document, answers=answers, submitted_at=timezone.now()
    )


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


def _bare(client, tournament):
    """A visit with no filter (a saved one would otherwise come back)."""
    return client.get(_url(tournament, clear=1))


def _names(page):
    return [c["config"].name for c in page.context["cards"]]


def test_the_votes_are_counted_from_submitted_versions_and_the_filters_narrow_the_cards(
    client, tournament, host, soccer, award
):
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
    assert card["voted"] == 1, "only submitted versions count"

    _submit(TeamFactory(league=soccer, name="One"), award, {"pick": ["a"], "why": "<p>Kind</p>"})
    _submit(TeamFactory(league=soccer, name="Two"), award, {"pick": ["a"]})
    _submit(TeamFactory(league=soccer, name="Three"), award, {"pick": ["b"]})
    TeamFactory(league=soccer, name="Silent")
    page = client.get(_url(tournament))
    assert page.status_code == 200
    card = page.context["cards"][0]
    first = card["sections"][0]
    assert [(r["label"], r["votes"]) for r in first["rows"]] == [("Alpha", 3), ("Beta", 1)]
    assert [v["team"].name for v in first["voters"]] == ["Changed", "One", "Three", "Two"]
    assert card["voted"] == 4 and card["reached"] == 6
    html = page.content.decode()
    assert "<p>Kind</p>" in html and "Voting" in html and "Whom do you vote for?" in html
    assert 'data-sortable id="answers-' in html and 'data-sort-value="3"' in html

    page = client.get(_url(tournament, block="Feedback"))
    assert _sections(page) == [("Award vote", "Feedback", "How was it?")]
    assert "Whom do you vote for?" not in page.content.decode()

    DocumentFactory(
        league=soccer, name="Other", blocks=[_block("o", "Elsewhere", _choice("z", "Pick"))]
    )
    page = client.get(_url(tournament, block="Feedback"))
    assert [c["config"].pk for c in page.context["cards"]] == [award.pk]
    assert "1 of 2 documents" in page.content.decode()
    assert _sections(client.get(_url(tournament, q="whom"))) == [
        ("Award vote", "Voting", "Whom do you vote for?")
    ]
    page = client.get(_url(tournament, document="Other"))
    assert _names(page) == ["Other"]
    nothing = client.get(_url(tournament, q="zzz"))
    assert nothing.context["cards"] == []
    assert "No choice questions match these filters" in nothing.content.decode()

    DocumentFactory(
        league=soccer,
        name="Plain",
        blocks=[_block("b", "Notes", {"question_id": "n", "type": "input", "title": "Notes"})],
    )
    DocumentFactory(league=soccer, name="Empty", blocks=[])
    assert sorted(_names(_bare(client, tournament))) == ["Award vote", "Other"]

    many = DocumentFactory(
        league=soccer,
        name="Many",
        blocks=[_block("b", "Block", _choice("q", "Pick some", max_choices=2))],
    )
    _submit(TeamFactory(league=soccer), many, {"q": ["a", "b"]})
    _submit(TeamFactory(league=soccer), many, {"q": ["a", "gone"]})
    card = next(c for c in _bare(client, tournament).context["cards"] if c["config"] == many)
    assert [(r["label"], r["votes"]) for r in card["sections"][0]["rows"]] == [
        ("Alpha", 2),
        ("Beta", 1),
        ("(an option that was removed)", 1),
    ]

    award.requirement = "off"
    award.save()
    assert "Award vote" not in _names(_bare(client, tournament)), "an off document is left out"

    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue")
    DocumentFactory(league=rescue, name="Rescue vote", blocks=[_block("b", "B", _choice("q", "Q"))])
    client.force_login(add_staff(tournament, "soccer.committee"))
    page = _bare(client, tournament)
    assert "Rescue vote" not in _names(page), "a league committee sees only its own leagues"
    assert "Other" in _names(page)


def test_cards_are_ordered_by_league_then_document_and_an_empty_state_says_so(
    client, tournament, host, soccer
):
    DocumentFactory(league=soccer, name="Plain", blocks=[])
    page = client.get(_url(tournament))
    assert page.context["cards"] == []
    assert "No document has a choice question yet" in page.content.decode()

    # Move soccer off its sequence `order` first: it may be 0, which rescue takes.
    soccer.order = 1
    soccer.save()
    rescue = LeagueFactory(tournament=tournament, abbrev="RL", league_type="rescue", order=0)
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

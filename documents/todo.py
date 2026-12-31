"""The to-do items of a league's documents: no deadline, no rubric, no reviewers.

The same for every sport (a document belongs to one league), so ``core.setup.todo`` calls this beside
the sport's own provider. Missing hand-ins are not a to-do here (they are the Status page's
"Missing" filter); how documents count is the Overall graph on the Ranking page.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from django.db.models import Count, Exists, OuterRef
from django.urls import reverse

from core.models import League
from core.roles import Cap
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.setup.todo_rules import DOCUMENTS, TodoKind
from documents.models import Document, ReviewBlock, Reviewer

KINDS = (
    TodoKind("item_deadline", "A document has no deadline", DOCUMENTS, due="the first day"),
    TodoKind("item_rubric", "A document has no rubric", DOCUMENTS, due="the first day"),
    TodoKind(
        "item_reviewers", "Documents to review but no reviewers", DOCUMENTS, due="the first day"
    ),
)


@dataclass
class LeagueDocuments:
    #: Documents that are on and have no deadline.
    no_deadline: int = 0
    #: ``[(pk, name)]`` of on, counting, scored documents that have no rubric yet.
    no_rubric: list = field(default_factory=list)
    #: On documents that have a rubric: reviewers are needed for them.
    reviewable: int = 0
    reviewers: int = 0


def load(ctx: TodoContext) -> dict[int, LeagueDocuments]:
    """``{league_id: LeagueDocuments}`` for the context's leagues."""
    return load_for([league.pk for league in ctx.leagues])


def load_for(league_ids) -> dict[int, LeagueDocuments]:
    """``{league_id: LeagueDocuments}`` for ``league_ids``: two queries however many."""
    league_ids = list(league_ids)
    out = {pk: LeagueDocuments() for pk in league_ids}
    documents = (
        Document.objects.on()
        .filter(league_id__in=league_ids)
        .annotate(has_rubric=Exists(ReviewBlock.objects.filter(document=OuterRef("pk"))))
        .order_by("order", "id")
    )
    for document in documents:
        row = out[document.league_id]
        if document.default_deadline is None:
            row.no_deadline += 1
        if document.has_rubric:
            row.reviewable += 1
        elif document.counts_toward_ranking and not document.is_unscored:
            row.no_rubric.append((document.pk, document.name))
    for league_id, count in (
        Reviewer.objects.filter(league_id__in=league_ids)
        .values_list("league_id")
        .annotate(n=Count("pk"))
        .order_by()
    ):
        out[league_id].reviewers = count
    return out


def findings(league: League, data: LeagueDocuments, slug: str) -> list[dict]:
    """What a league's documents still need, the one rule and wording the to-do list and the
    hub's prompts share: ``[{"key", "title", "hint", "url", "required", "step"}]``."""
    hub = reverse("documents:hub", kwargs={"slug": slug})
    out = []
    if data.no_deadline:
        many = data.no_deadline != 1
        out.append(
            {
                "key": f"league:{league.pk}:no_deadline",
                "title": (
                    f"{data.no_deadline} document{'s' if many else ''} in {league.abbrev} "
                    f"{'have' if many else 'has'} no deadline"
                ),
                "hint": "Tick them on the documents page and set one deadline from the bar on top.",
                "url": hub,
                "required": False,
                "step": "item_deadline",
            }
        )
    for pk, name in data.no_rubric:
        out.append(
            {
                "key": f"league:{league.pk}:rubric:{pk}",
                "title": f"{name} ({league.abbrev}) has no rubric yet",
                "hint": "Reviewers need a rubric to score it. Set one in the document's settings.",
                "url": reverse(
                    "documents:settings",
                    kwargs={"slug": slug, "abbrev": league.abbrev, "pk": pk},
                ),
                "required": True,
                "step": "item_rubric",
            }
        )
    if data.reviewable and not data.reviewers:
        out.append(
            {
                "key": f"league:{league.pk}:no_reviewers",
                "title": f"{league.abbrev} has documents to review but no reviewers",
                "hint": "Give someone the Document reviewer role under People.",
                "url": reverse("documents:reviewers", kwargs={"slug": slug}),
                "required": True,
                "step": "item_reviewers",
            }
        )
    return out


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    data = ctx.data.get("documents", {}).get(league.pk)
    if data is None:
        return []
    return [
        ctx.item(
            league=league,
            stage=None,
            phase=PHASE_SETUP + 5,
            cap=Cap.DOCS_CONFIGURE,
            due=ctx.event_start,
            done=False,
            **finding,
        )
        for finding in findings(league, data, ctx.tournament.slug)
    ]

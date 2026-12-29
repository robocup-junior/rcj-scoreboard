"""The Answers tab: for each document with a choice question, the votes per option and each
team's vote with its other answers (the "Why?"). Only submitted versions count, never drafts."""

from django.db.models import Count, OuterRef, Prefetch, Subquery
from django.utils.translation import gettext
from django.views.generic import TemplateView

from core.models import Team
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from documents.blocks import choice_keys, choice_labels, is_empty_answer, shown_answer
from documents.hub import DocumentsTabMixin
from documents.models import Document, Submission, SubmissionVersion
from documents.nav import ANSWERS_LIST


def _blocks_with_choices(config):
    """``(block title, [choice question, ...])`` for each block of ``config`` that has a choice
    question, in form order. Blocks the builder cannot read are skipped."""
    for block in config.blocks or []:
        if not isinstance(block, dict) or not isinstance(block.get("questions"), list):
            continue
        questions = [
            q for q in block["questions"] if isinstance(q, dict) and q.get("type") == "choice"
        ]
        if questions:
            yield block.get("title") or "", questions


def _submitted_answers(config):
    """``[(team, answers)]`` for each hand-in of ``config`` that was submitted, by team name:
    the newest version's answers, never the live draft."""
    submissions = (
        Submission.objects.filter(document=config, submitted_at__isnull=False)
        .select_related("team")
        .prefetch_related(
            # Only the newest version is read (``Submission.submitted_version``).
            Prefetch(
                "versions",
                queryset=SubmissionVersion.objects.filter(
                    pk=Subquery(
                        SubmissionVersion.objects.filter(submission=OuterRef("submission"))
                        .order_by("-saved_at", "-pk")
                        .values("pk")[:1]
                    )
                ),
            )
        )
        .order_by("team__name")
    )
    return [(s.team, version.answers) for s in submissions if (version := s.submitted_version())]


def vote_rows(question, submitted) -> list[dict]:
    """The options of ``question`` with their votes, most votes first (ties in option order),
    each with ``percent`` of the top row for the bar. An option nobody picked is left out."""
    tally = {}
    for _team, answers in submitted:
        for key in choice_keys(answers.get(question["question_id"])):
            tally[key] = tally.get(key, 0) + 1
    labels = {o["key"]: o["label"] for o in question.get("options") or []}
    order = {o["key"]: i for i, o in enumerate(question.get("options") or [])}
    rows = sorted(
        (
            {
                "key": key,
                "label": labels.get(key, gettext("(an option that was removed)")),
                "votes": n,
            }
            for key, n in tally.items()
        ),
        key=lambda r: (-r["votes"], order.get(r["key"], len(order)), r["label"]),
    )
    top = max((r["votes"] for r in rows), default=0)
    for row in rows:
        row["percent"] = round(100 * row["votes"] / top) if top else 0
    return rows


def _other_answers(config, answers) -> list[dict]:
    """The answers of one hand-in outside the choice and file questions (the "Why?" text),
    each ``{"title", "value", "html"}``; blank ones are left out."""
    out = []
    for block in config.blocks or []:
        if not isinstance(block, dict) or not isinstance(block.get("questions"), list):
            continue
        for question in block["questions"]:
            if not isinstance(question, dict) or question.get("type") in (
                "choice",
                "explanationOnly",
                "file",
            ):
                continue
            value = answers.get(question.get("question_id"))
            if is_empty_answer(value):
                continue
            out.append(
                {
                    "title": question.get("title", ""),
                    "value": shown_answer(question, value),
                    "html": question.get("type") == "input",
                }
            )
    return out


def answers_card(config, reached, *, block=None, query=""):
    """``{"config", "sections", "voted", "reached"}`` of ``config``: one section per choice
    question (of the block titled ``block``, whose question title contains ``query``, when
    given) with its vote ``rows`` and the ``voters`` (each team that picked, with its other
    answers). ``sections`` is empty when nothing matches."""
    submitted = _submitted_answers(config)
    query = query.strip().lower()
    others = {}

    def others_of(team, answers):
        """The "Why?" of ``team``, read once and only when a section lists it."""
        if team.pk not in others:
            others[team.pk] = _other_answers(config, answers)
        return others[team.pk]

    sections = []
    for title, questions in _blocks_with_choices(config):
        if block is not None and title != block:
            continue
        for question in questions:
            if query and query not in (question.get("title") or "").lower():
                continue
            qid = question["question_id"]
            sections.append(
                {
                    "block": title,
                    "question": question,
                    "rows": vote_rows(question, submitted),
                    "voters": [
                        {
                            "team": team,
                            "picked": ", ".join(choice_labels(question, answers.get(qid))),
                            "others": others_of(team, answers),
                        }
                        for team, answers in submitted
                        if choice_keys(answers.get(qid))
                    ],
                }
            )
    return {
        "config": config,
        "card_id": f"answers-{config.pk}",
        "sections": sections,
        "voted": len(submitted),
        "reached": reached,
    }


class AnswersView(DocumentsTabMixin, TemplateView):
    """League, Document, Block and question-text filters, saved per user and sport
    (``core.web.saved_filters``)."""

    template_name = "documents/answers.html"
    active_tab = "answers"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        order = {league.pk: i for i, league in enumerate(leagues)}
        configs = sorted(
            (
                c
                for c in Document.objects.on().filter(league__in=leagues).select_related("league")
                if any(True for _ in _blocks_with_choices(c))
            ),
            key=lambda c: (order[c.league_id], c.name.lower(), c.pk),
        )
        document_names = sorted({c.name for c in configs})
        block_names = sorted({t for c in configs for t, _ in _blocks_with_choices(c)})
        spec = FilterSpec(
            key=sport_key(ANSWERS_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within=set(order)),
                "document": lambda raw: raw if raw in document_names else None,
                "block": lambda raw: raw if raw in block_names else None,
                "q": clean_text,
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        chosen = {league.pk for league in state.values.get("league", [])}
        document = state.values.get("document")
        block = state.values.get("block")
        query = state.values.get("q", "")
        team_counts = dict(
            Team.objects.filter(league__in=leagues)
            .values_list("league_id")
            .annotate(n=Count("pk"))
            .order_by()
        )
        cards = []
        for config in configs:
            if (chosen and config.league_id not in chosen) or (
                document and config.name != document
            ):
                continue
            card = answers_card(
                config, team_counts.get(config.league_id, 0), block=block, query=query
            )
            if card["sections"]:
                cards.append(card)
        ctx.update(
            {
                "cards": cards,
                "any_documents": bool(configs),
                "league_groups": league_filter_groups(leagues),
                "selected_leagues": sorted(chosen),
                "document_names": document_names,
                "block_names": block_names,
                "document": document,
                "block": block,
                "q": query,
                **filter_bar_context(
                    spec,
                    state,
                    shown=len(cards),
                    total=len(configs),
                    noun="document",
                    choices=(
                        ("document", gettext("Document"), {n: n for n in document_names}),
                        ("block", gettext("Block"), {n: n for n in block_names}),
                    ),
                    q_label=gettext("Question"),
                ),
            }
        )
        return ctx

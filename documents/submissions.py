"""The Status tab: one row per team and document, missing ones included, with status chips and
filters, and each reviewer's progress. Its buttons open the message editor: "Message the selected
teams" and "Remind reviewers" (the reviewers ``pending_reviewers`` lists)."""

from collections import defaultdict
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cached_property
from typing import NamedTuple

from django.db.models import OuterRef, Prefetch, Subquery
from django.urls import reverse
from django.utils.http import urlencode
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
from documents.conflicts import conflict_reasons_many
from documents.graphs import overall
from documents.graphs.rubric import breakdowns
from documents.hub import DocumentsTabMixin
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    ReviewQuestion,
    Submission,
    SubmissionVersion,
)
from documents.nav import STATUS_LIST, STATUS_REVIEWERS_LIST
from documents.review_todo import review_state
from documents.scoring import is_scored, question_top
from documents.submit import status_of

STATUSES = (
    ("missing", "Missing"),
    ("draft", "Draft"),
    ("submitted", "Handed in"),
    ("late", "Handed in late"),
    ("reviewed", "Reviewed"),
)


class ReviewFacts(NamedTuple):
    """What the Status page reads of one ``Review``."""

    scores: dict
    submitted_at: object
    comments: dict
    conflict_declared_at: object = None
    conflict_reason: str = ""
    reopen_requested_at: object = None
    unassigned_at: object = None
    reviewed_version_id: object = None

    @property
    def counts(self) -> bool:
        """Submitted, and neither a declared conflict nor an unassigned reviewer."""
        return bool(self.submitted_at) and not self.conflict_declared_at and not self.unassigned_at


@dataclass
class ReviewerProgress:
    """One reviewer's part in one team's document: how far they are on this team's document, and any conflict."""

    reviewer: object  # the core.User
    #: "not_started", "in_progress", "submitted", "changed" (the team handed in a newer version), "skipped" (an unconfirmed conflict) or
    #: "conflict_declared" (the reviewer declared one; an organizer clears it).
    state: str
    answered: int = 0
    total: int = 0
    submitted_at: object = None
    conflict: str = ""
    conflict_confirmed: bool = False
    conflict_reason: str = ""
    reopen_requested: bool = False
    #: When they asked to reopen it; None without ``reopen_requested``.
    reopen_requested_at: object = None
    #: Organizer-only: ``[(block title or "Overall", text)]`` in rubric order, empty ones omitted.
    comments: list[tuple[str, str]] = field(default_factory=list)

    @property
    def expected(self) -> bool:
        """Whether the reviewer is meant to review this team (a conflict that no host confirmed
        leaves the team out of their work, and so does one they declared themselves)."""
        return self.state not in ("skipped", "conflict_declared")

    @property
    def missing(self) -> bool:
        return self.expected and self.state != "submitted"


@dataclass
class SubmissionRow:
    team: Team
    config: Document
    status: str
    deadline: object
    handed_in_at: object
    reviewers: list[ReviewerProgress] = field(default_factory=list)
    #: The points the document's scoring graph gives the counted reviews (None: no counted
    #: review), out of ``max_points``, the most the document's rubric can give.
    points: Decimal | None = None
    #: The points before the late penalty, when the graph has a penalty (else None), and the
    #: penalty (percent) taken off them.
    raw_points: Decimal | None = None
    penalty_percent: int = 0
    reviews_counted: int = 0
    max_points: Decimal = Decimal(0)
    #: A draft's progress, ``(answered, total)`` questions (None unless ``status`` is "draft").
    draft_progress: tuple[int, int] | None = None
    #: Handed in, and the team's live draft has since changed (not submitted yet).
    unsubmitted_changes: bool = False
    #: The organizer's read-only view of the hand-in (empty until the team handed in).
    open_url: str = ""

    @property
    def handed_in(self) -> bool:
        """Submitted at least once; a draft is not a hand-in and reviewers never see it."""
        return self.status not in ("missing", "draft")

    @property
    def reviewers_expected(self) -> int:
        return sum(1 for r in self.reviewers if r.expected)

    @property
    def reviewers_done(self) -> int:
        return sum(1 for r in self.reviewers if r.state == "submitted")

    @property
    def reviewers_missing(self) -> bool:
        """Handed in, and at least one assigned reviewer has not submitted."""
        return self.handed_in and any(r.missing for r in self.reviewers)


_NO_REVIEW = ReviewFacts({}, None, {})


class _ReviewerProgressIndex:
    """Everything the per-reviewer progress of the documents ``configs`` (of one tournament)
    needs, read in a fixed number of queries (assignments, rubric blocks with their questions,
    reviews, and the conflicts of all reviewers with all teams), whatever the number of rows
    and reviewers."""

    def __init__(self, configs, teams_by_league, reviews, tournament):
        self.tournament = tournament
        self.teams_by_league = teams_by_league
        self.reviews = reviews  # {(submission pk, user pk): ReviewFacts}
        blocks = ReviewBlock.objects.filter(document__in=configs).prefetch_related("questions")
        self.blocks = {b.pk: b for b in blocks}
        self.block_order = {b.pk: (b.order, b.pk) for b in blocks}
        self.blocks_of_document = defaultdict(list)
        for b in blocks:
            self.blocks_of_document[b.document_id].append(b.pk)
        #: {document pk: {None | team pk: {Reviewer: set of block ids}}}
        self.assigned = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
        #: {(document pk, team pk, Reviewer pk)} of conflicts a host confirmed
        self.confirmed = set()
        for a in ReviewAssignment.objects.filter(review_block__document__in=configs).select_related(
            "reviewer__user"
        ):
            document_id = self.blocks[a.review_block_id].document_id
            self.assigned[document_id][a.team_id][a.reviewer].add(a.review_block_id)
            if a.conflict_confirmed:
                self.confirmed.add((document_id, a.team_id, a.reviewer.pk))

    @cached_property
    def _conflicts(self) -> dict[int, dict[int, list[str]]]:
        """``{user id: {team id: [reason]}}`` of every assigned reviewer with every team."""
        users = {
            reviewer.user.pk: reviewer.user
            for by_team in self.assigned.values()
            for reviewers in by_team.values()
            for reviewer in reviewers
        }
        teams = [team for teams in self.teams_by_league.values() for team in teams]
        if not users or not teams:
            return {}
        return conflict_reasons_many(users.values(), self.tournament, teams)

    def _conflict_of(self, user, team) -> str:
        return "; ".join(self._conflicts.get(user.pk, {}).get(team.pk, []))

    def _comments_of(self, config, comments) -> list[tuple[str, str]]:
        """``[(block title or "Overall", text)]`` in rubric order, empty comments left out."""
        out = []
        for block_id in sorted(
            self.blocks_of_document[config.pk], key=self.block_order.__getitem__
        ):
            text = (comments or {}).get(str(block_id), "")
            if text.strip():
                out.append((self.blocks[block_id].title, text))
        overall = (comments or {}).get("overall", "")
        if overall.strip():
            out.append(("Overall", overall))
        return out

    def progress(self, config, team, submission) -> list[ReviewerProgress]:
        by_team = self.assigned.get(config.pk)
        if not by_team:
            return []
        blocks_of = defaultdict(set)  # Reviewer -> block ids, for this team
        for scope in (None, team.pk):
            for reviewer, block_ids in by_team.get(scope, {}).items():
                blocks_of[reviewer] |= block_ids
        out = []
        for reviewer, block_ids in sorted(blocks_of.items(), key=lambda kv: kv[0].user.email):
            user = reviewer.user
            ordered = sorted(block_ids, key=self.block_order.__getitem__)
            question_ids = [str(q.pk) for b in ordered for q in self.blocks[b].questions.all()]
            reasons = self._conflict_of(user, team)
            confirmed = (config.pk, team.pk, reviewer.pk) in self.confirmed
            row = self.reviews.get((submission.pk, user.pk)) if submission else None
            facts = row or _NO_REVIEW
            scores, submitted_at, comments = facts.scores, facts.submitted_at, facts.comments
            answered = sum(1 for q in question_ids if is_scored(scores.get(q)))
            if facts.conflict_declared_at:
                state = "conflict_declared"
            elif reasons and not confirmed:
                state = "skipped"
            else:
                newest = submission.submitted_version() if submission else None
                state = review_state(row, newest.pk if newest else None, answered)
            asked_at = facts.reopen_requested_at if state == "submitted" else None
            out.append(
                ReviewerProgress(
                    reviewer=user,
                    state=state,
                    answered=answered,
                    total=len(question_ids),
                    submitted_at=submitted_at,
                    conflict=reasons,
                    conflict_confirmed=bool(reasons) and confirmed,
                    conflict_reason=facts.conflict_reason,
                    reopen_requested=bool(asked_at),
                    reopen_requested_at=asked_at,
                    comments=self._comments_of(config, comments),
                )
            )
        return out


def submission_rows(
    tournament, leagues, *, with_reviewers=False, with_points=True
) -> list[SubmissionRow]:
    """Every (team, document) pair of ``leagues`` for documents that are on: handed in, late,
    or missing. ``with_reviewers`` adds each row's per-reviewer progress
    (``SubmissionRow.reviewers``). Without ``with_points`` nothing is scored: the rows are the
    same, but ``points``, ``raw_points`` and ``max_points`` stay empty (the to-do list)."""
    configs = list(
        Document.objects.on()
        .filter(tournament=tournament, league__in=leagues)
        .select_related("league__tournament")
        .order_by("league__order", "league__name", "order", "id")
    )
    teams = defaultdict(list)
    for team in (
        Team.objects.filter(league__in={c.league_id for c in configs})
        .select_related("league")
        .order_by("name")
    ):
        teams[team.league_id].append(team)
    documents = {
        (s.document_id, s.team_id): s
        for s in Submission.objects.filter(document__in=configs)
        .select_related("document", "team")
        .prefetch_related(
            "files",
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
            ),
        )
    }
    # "Reviewed": at least one reviewer has submitted their review of the hand-in.
    reviews = {
        (row[0], row[1]): ReviewFacts(*row[2:])
        for row in Review.objects.filter(submission__document__in=configs).values_list(
            "submission_id",
            "reviewer_id",
            "scores",
            "submitted_at",
            "comments",
            "conflict_declared_at",
            "conflict_reason",
            "reopen_requested_at",
            "unassigned_at",
            "reviewed_version_id",
        )
    }
    league_of = {c.pk: c.league_id for c in configs}
    holders = set(
        Reviewer.objects.filter(league_id__in=set(league_of.values())).values_list(
            "league_id", "user_id"
        )
    )
    document_of = {s.pk: s.document_id for s in documents.values()}

    def counts(key, facts) -> bool:
        """``coverage.counting_reviews_qs``, for a review already read."""
        return facts.counts and (league_of[document_of[key[0]]], key[1]) in holders

    reviewed = {key[0] for key, facts in reviews.items() if counts(key, facts)}
    # The most each document's rubric can give.
    max_points = defaultdict(Decimal)
    if with_points:
        for question in ReviewQuestion.objects.filter(
            review_block__document__in=configs
        ).select_related("review_block"):
            max_points[question.review_block.document_id] += question_top(question)
    counted_reviews = defaultdict(int)  # submission pk -> how many counted reviews
    for key, facts in reviews.items():
        if counts(key, facts):
            counted_reviews[key[0]] += 1
    scored_configs = {
        config_pk for (config_pk, _team), d in documents.items() if counted_reviews[d.pk]
    }
    evaluations = {}  # one evaluation per league, for all its documents
    graph_scores = {}
    for c in configs:
        if with_points and c.pk in scored_configs:
            if c.league_id not in evaluations:
                evaluations[c.league_id] = overall.evaluate(c.league)
            graph_scores[c.pk] = breakdowns(c, evaluations[c.league_id])
    index = _ReviewerProgressIndex(configs, teams, reviews, tournament) if with_reviewers else None
    rows = []
    for config in configs:
        for team in teams[config.league_id]:
            document = documents.get((config.pk, team.pk))
            counted = counted_reviews[document.pk] if document else 0
            result = graph_scores[config.pk][team.pk] if counted and with_points else None
            points = result["score"] if result else None
            raw_points = result["before_penalty"] if result else None
            progress, changed = None, False
            if document is not None:
                state = status_of(document)
                changed = state["key"] == "changed"
                if state["key"] == "draft":
                    progress = (state["answered"], state["total"])
            if document is not None and document.submitted_at:
                status = (
                    "reviewed"
                    if document.pk in reviewed
                    else "late"
                    if document.late
                    else "submitted"
                )
            else:
                status = "draft" if progress else "missing"
            rows.append(
                SubmissionRow(
                    team=team,
                    config=config,
                    status=status,
                    deadline=document.effective_deadline(config)
                    if document
                    else config.default_deadline,
                    handed_in_at=document.submitted_at if document else None,
                    reviewers=index.progress(config, team, document) if index else [],
                    points=points,
                    raw_points=raw_points,
                    penalty_percent=document.penalty_percent
                    if raw_points not in (None, points)
                    else 0,
                    reviews_counted=counted,
                    max_points=max_points[config.pk],
                    draft_progress=progress,
                    unsubmitted_changes=changed,
                    open_url=(
                        reverse(
                            "documents:review_overview",
                            kwargs={
                                "slug": tournament.slug,
                                "abbrev": team.league.abbrev,
                                "pk": config.pk,
                                "team_pk": team.pk,
                            },
                        )
                        if document is not None and document.submitted_at
                        else ""
                    ),
                )
            )
    return rows


def pending_from_rows(rows, *, league_ids=None, item=None) -> dict:
    """``{reviewer user: [(team, document), ...]}`` of the reviews still to do in ``rows`` (from
    ``submission_rows(..., with_reviewers=True)``; those of the leagues ``league_ids`` when
    given, of the documents named ``item`` when given): handed-in hand-ins whose assigned
    reviewer has not submitted. A reviewer with nothing left is not listed; a team that has not
    handed in, or that a conflict leaves the reviewer out of, owes nothing."""
    pending = {}
    for row in rows:
        if not row.handed_in:
            continue
        if league_ids and row.config.league_id not in league_ids:
            continue
        if item and row.config.name != item:
            continue
        for progress in row.reviewers:
            if progress.missing:
                pending.setdefault(progress.reviewer, []).append((row.team, row.config))
    return pending


def pending_reviewers(tournament, leagues, *, item=None) -> dict:
    """``pending_from_rows`` of the rows of ``leagues`` (for a caller with no rows at hand)."""
    return pending_from_rows(submission_rows(tournament, leagues, with_reviewers=True), item=item)


def missing_documents(tournament, names=None) -> dict[int, list[str]]:
    """``{team pk: [document names]}`` of the documents each team still has to hand in, for the
    documents that are on. ``names`` narrows it to those names (blank: every document). A team
    that has handed in everything is a key with an empty list, so the caller can tell
    "complete" from "has no documents". A hand-in counts once it is submitted; a draft does
    not."""
    documents = Document.objects.on().filter(tournament=tournament)
    if names:
        documents = documents.filter(name__in=names)
    by_league: dict[int, list] = {}
    for document in documents.order_by("order", "id"):
        by_league.setdefault(document.league_id, []).append(document)
    handed_in = set(
        Submission.objects.filter(document__in=documents, submitted_at__isnull=False).values_list(
            "team_id", "document_id"
        )
    )
    return {
        team_id: [
            document.name
            for document in by_league.get(league_id, [])
            if (team_id, document.pk) not in handed_in
        ]
        for team_id, league_id in Team.objects.filter(league__tournament=tournament).values_list(
            "pk", "league_id"
        )
    }


def document_names(tournament) -> list[str]:
    """The names of the tournament's documents that are on, once each, in order."""
    names = (
        Document.objects.on()
        .filter(tournament=tournament)
        .order_by("order", "id")
        .values_list("name", flat=True)
    )
    return list(dict.fromkeys(names))


def open_review_texts(tournament, leagues, item=None) -> dict[str, str]:
    """``{reviewer email (lower case): "Poster (Alpha), TDP (Beta)"}``: each reviewer's own
    unfinished reviews (see ``pending_reviewers``), as the "Remind reviewers" message names them."""
    return {
        user.email.lower(): ", ".join(f"{doc.name} ({team.name})" for team, doc in reviews)
        for user, reviews in pending_reviewers(tournament, leagues, item=item).items()
        if user.email
    }


def filter_rows(rows, *, leagues=(), item=None, required_only=False, query="", status=None):
    """The rows left by the page's filters (the status chip is applied last, so the chip counts
    show what each status would leave of the other filters)."""
    query = (query or "").strip().lower()
    out = [
        r
        for r in rows
        if (not leagues or r.team.league_id in leagues)
        and (item is None or r.config.name == item)
        and (not required_only or r.config.requirement == Document.Requirement.REQUIRED)
        and (not query or query in r.team.name.lower())
    ]
    return out, ([r for r in out if r.status == status] if status else out)


REVIEW_STATES = (
    ("done", "Done"),
    ("in_progress", "In progress"),
    ("not_started", "Not started"),
)
_STATE_OF = {
    "submitted": "done",
    "in_progress": "in_progress",
    "changed": "in_progress",
    "not_started": "not_started",
}


def reviewer_table(rows, *, leagues=(), query="", item=None, state=None) -> list[dict]:
    """The per-reviewer view of ``rows``: for each reviewer, the handed-in documents they are to
    review, with their progress, and how many are done. A team that has not handed in has
    nothing to review yet and is left out, as is one the reviewer is left out of by a conflict.

    ``leagues`` and ``item`` narrow the rows, ``query`` the reviewers (name or email), and
    ``state`` (one of ``REVIEW_STATES``) the lines listed, and with them the reviewers shown.
    The counts are those of the reviewer's work in the rows kept, whatever the state."""
    query = (query or "").strip().lower()
    by_reviewer: dict[int, dict] = {}
    for row in rows:
        if not row.handed_in:
            continue
        if (leagues and row.team.league_id not in leagues) or (
            item is not None and row.config.name != item
        ):
            continue
        for progress in row.reviewers:
            user = progress.reviewer
            if not progress.expected or (
                query and query not in f"{user.get_full_name()} {user.email}".lower()
            ):
                continue
            entry = by_reviewer.setdefault(user.pk, {"reviewer": user, "lines": [], "done": 0})
            entry["lines"].append({"row": row, "progress": progress})
            entry["done"] += progress.state == "submitted"
    out = []
    for entry in sorted(by_reviewer.values(), key=lambda e: e["reviewer"].email):
        entry["total"] = len(entry["lines"])
        entry["left"] = entry["total"] - entry["done"]
        if state:
            entry["lines"] = [
                line for line in entry["lines"] if _STATE_OF.get(line["progress"].state) == state
            ]
        if entry["lines"]:
            out.append(entry)
    return out


class SubmissionsView(DocumentsTabMixin, TemplateView):
    """Two filter bars, each saved per user and sport (``core.web.saved_filters``): the hand-ins
    (``league``, ``item``, ``status``, ``q``, ``required``) and the reviewers (``r_`` fields).
    Each bar carries the other's choice as hidden inputs, so the URL always names both."""

    template_name = "documents/submissions.html"
    active_tab = "submissions"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        sport = self.sport
        leagues = self.leagues()
        mine = {league.pk for league in leagues}
        rows = submission_rows(self.tournament, leagues, with_reviewers=True)
        item_names = sorted({r.config.name for r in rows})
        r_item_names = sorted({r.config.name for r in rows if r.reviewers and r.handed_in})

        spec = FilterSpec(
            key=sport_key(STATUS_LIST, sport),
            fields={
                "league": leagues_cleaner(self.tournament, within=mine),
                "item": lambda raw: raw if raw in item_names else None,
                "status": lambda raw: raw if raw in dict(STATUSES) else None,
                "q": clean_text,
                "required": lambda raw: raw if raw == "1" else None,
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        r_spec = FilterSpec(
            key=sport_key(STATUS_REVIEWERS_LIST, sport),
            fields={
                "r_league": leagues_cleaner(self.tournament, within=mine),
                "r_q": clean_text,
                "r_document": lambda raw: raw if raw in r_item_names else None,
                "r_status": lambda raw: raw if raw in dict(REVIEW_STATES) else None,
            },
            multi=frozenset({"r_league"}),
            carry=("sport",),
            clear_param="r_clear",
        )
        state = resolve_filters(self.request, self.tournament, spec)
        r_state = resolve_filters(self.request, self.tournament, r_spec)
        values, r_values = state.values, r_state.values

        league_ids = {league.pk for league in values.get("league", [])}
        r_league_ids = {league.pk for league in r_values.get("r_league", [])}
        status = values.get("status")
        item = values.get("item")
        base, shown = filter_rows(
            rows,
            leagues=league_ids,
            item=item,
            required_only="required" in values,
            query=values.get("q", ""),
            status=status,
        )
        r_narrowed = r_league_ids or any(r_values.get(k) for k in ("r_q", "r_document", "r_status"))
        reviewer_all = reviewer_table(rows)
        reviewer_rows = (
            reviewer_table(
                rows,
                leagues=r_league_ids,
                query=r_values.get("r_q", ""),
                item=r_values.get("r_document"),
                state=r_values.get("r_status"),
            )
            if r_narrowed
            else reviewer_all
        )
        reviewer_total = len(reviewer_all)
        ctx.update(
            {
                "rows": shown,
                "reviewer_table": reviewer_rows,
                "league_groups": league_filter_groups(leagues),
                "selected_leagues": sorted(league_ids),
                "r_selected_leagues": sorted(r_league_ids),
                "r_q": r_values.get("r_q", ""),
                "r_document": r_values.get("r_document", ""),
                "r_state": r_values.get("r_status", ""),
                "review_states": REVIEW_STATES,
                "r_item_names": r_item_names,
                "status_chips": [
                    {
                        "key": key,
                        "label": label,
                        "count": sum(1 for r in base if r.status == key),
                        "on": status == key,
                    }
                    for key, label in STATUSES
                ],
                "total": len(base),
                "status": status or "",
                "item_names": item_names,
                "item": item or "",
                "required": "required" in values,
                "q": values.get("q", ""),
                "other_raw": r_state.raw,
                "r_other_raw": state.raw,
                **filter_bar_context(
                    spec,
                    state,
                    shown=len(shown),
                    total=len(rows),
                    noun="row",
                    q_label="Team",
                    choices=(
                        ("item", "Document", {name: name for name in item_names}),
                        ("status", "Status", dict(STATUSES)),
                        ("required", "Show", {"1": "Required documents only"}),
                    ),
                ),
            }
        )
        owing = pending_from_rows(rows, league_ids=r_league_ids, item=r_values.get("r_document"))
        if owing and self.staff.everything:  # only hosts may message people (mail scope)
            ctx["remind_reviewers_url"] = (
                reverse("tournament:mail_compose", kwargs={"slug": self.tournament.slug})
                + "?"
                + urlencode(
                    [
                        ("reviewers", ",".join(str(user.pk) for user in owing)),
                        *(("league", pk) for pk in sorted(r_league_ids)),
                        *([("item", r_values["r_document"])] if r_values.get("r_document") else []),
                    ]
                )
            )
        ctx["r_bar"] = filter_bar_context(
            r_spec,
            r_state,
            shown=len(reviewer_rows),
            total=reviewer_total,
            noun="reviewer",
            q_label="Volunteer",
            league_field="r_league",
            q_field="r_q",
            choices=(
                ("r_document", "Document", {name: name for name in r_item_names}),
                ("r_status", "Status", dict(REVIEW_STATES)),
            ),
        )
        return ctx

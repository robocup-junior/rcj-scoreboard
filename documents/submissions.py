"""The Status tab: one row per team and document, missing ones included, with status chips and
filters, and each reviewer's progress. Its buttons open the message editor: "Message the selected
teams" and "Remind reviewers" (the reviewers ``pending_reviewers`` lists)."""

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from decimal import Decimal

from django.urls import reverse
from django.utils.http import urlencode
from django.views.generic import TemplateView

from core.models import Team
from core.web.saved_filters import (
    clean_text,
    filter_bar_context,
)
from documents.coverage import counting_reviews_qs
from documents.graphs import overall
from documents.graphs.rubric import breakdowns
from documents.hub import DocumentsTabMixin
from documents.models import (
    Document,
    Submission,
    newest_version_prefetch,
)
from documents.nav import STATUS_LIST, STATUS_REVIEWERS_LIST
from documents.review_todo import ReviewerProgress, ReviewIndex, review_path
from documents.scoring import question_top
from documents.submit import status_of

STATUSES = (
    ("missing", "Missing"),
    ("draft", "Draft"),
    ("submitted", "Handed in"),
    ("late", "Handed in late"),
    ("reviewed", "Reviewed"),
)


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


def submission_rows(tournament, leagues) -> list[SubmissionRow]:
    """Every (team, document) pair of ``leagues`` for documents that are on: handed in, late,
    or missing, each with its reviewers' progress."""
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
        .prefetch_related("files", newest_version_prefetch())
    }
    #: {submission pk: how many of its reviews count}
    counted_reviews = Counter(
        counting_reviews_qs(submission__document__in=configs).values_list(
            "submission_id", flat=True
        )
    )
    index = ReviewIndex(tournament, configs, [t for of in teams.values() for t in of])
    evaluations = {}  # one evaluation per league, for all its documents
    rows = []
    for config in configs:
        questions = [q for block in index.blocks[config.pk] for q in block.questions.all()]
        max_points = sum(map(question_top, questions), Decimal(0))
        handed = [(team, documents.get((config.pk, team.pk))) for team in teams[config.league_id]]
        scores = {}
        if any(s and counted_reviews[s.pk] for _team, s in handed):
            if config.league_id not in evaluations:
                evaluations[config.league_id] = overall.evaluate(config.league)
            scores = breakdowns(config, evaluations[config.league_id])
        for team, submission in handed:
            counted = counted_reviews[submission.pk] if submission else 0
            row = SubmissionRow(
                team=team,
                config=config,
                status="missing",
                deadline=config.default_deadline,
                handed_in_at=None,
                reviews_counted=counted,
                max_points=max_points,
            )
            if submission is not None:
                _fill_from(row, submission, scores[team.pk] if counted else None)
                newest = submission.submitted_version()
                row.reviewers = index.progress(
                    config, team, submission, newest.pk if newest else None
                )
            else:
                row.reviewers = index.progress(config, team, None, None)
            rows.append(row)
    return rows


def _fill_from(row, submission, result) -> None:
    """What ``submission`` says of its ``row``; ``result``: its points (``graphs.rubric.breakdowns``),
    None when no review counts."""
    draft = status_of(submission)
    row.deadline = submission.effective_deadline(row.config)
    row.handed_in_at = submission.submitted_at
    row.unsubmitted_changes = draft["key"] == "changed"
    if draft["key"] == "draft":
        row.draft_progress = (draft["answered"], draft["total"])
    if submission.submitted_at:
        row.status = (
            "reviewed" if row.reviews_counted else "late" if submission.late else "submitted"
        )
        row.open_url = review_path(
            "overview",
            row.config.tournament,
            row.team.league,
            pk=row.config.pk,
            team_pk=row.team.pk,
        )
    elif row.draft_progress:
        row.status = "draft"
    if result is not None:
        row.points, row.raw_points = result["score"], result["before_penalty"]
        if row.raw_points not in (None, row.points):
            row.penalty_percent = submission.penalty_percent


def narrow(rows, *, leagues=(), item=None) -> list[SubmissionRow]:
    """The ``rows`` of the leagues (pks) ``leagues`` and the documents named ``item``, when given."""
    return [
        r
        for r in rows
        if (not leagues or r.config.league_id in leagues) and (not item or r.config.name == item)
    ]


def pending_from_rows(rows) -> dict:
    """``{reviewer user: [(team, document), ...]}`` of the reviews still to do in ``rows``:
    handed-in hand-ins whose assigned reviewer has not submitted. A reviewer with nothing left is
    not listed; a team that has not handed in, or that a conflict leaves the reviewer out of, owes
    nothing."""
    pending = {}
    for row in rows:
        for progress in row.reviewers if row.handed_in else ():
            if progress.missing:
                pending.setdefault(progress.reviewer, []).append((row.team, row.config))
    return pending


def pending_reviewers(tournament, leagues, *, item=None) -> dict:
    """``pending_from_rows`` of the rows of ``leagues`` (for a caller with no rows at hand)."""
    return pending_from_rows(narrow(submission_rows(tournament, leagues), item=item))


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
        for r in narrow(rows, leagues=leagues, item=item)
        if (not required_only or r.config.requirement == Document.Requirement.REQUIRED)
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


def reviewer_table(rows, *, query="", state=None) -> list[dict]:
    """The per-reviewer view of ``rows``: for each reviewer, the handed-in documents they are to
    review, with their progress, and how many are done. A team that has not handed in has
    nothing to review yet and is left out, as is one the reviewer is left out of by a conflict.

    ``query`` narrows the reviewers (name or email), and ``state`` (one of ``REVIEW_STATES``) the
    lines listed, and with them the reviewers shown. The counts are those of the reviewer's work
    in ``rows``, whatever the state."""
    query = (query or "").strip().lower()
    by_reviewer: dict[int, dict] = {}
    for row in rows:
        if not row.handed_in:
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
        rows = submission_rows(self.tournament, self.leagues())
        item_names = sorted({r.config.name for r in rows})
        r_item_names = sorted({r.config.name for r in rows if r.reviewers and r.handed_in})

        spec, state = self.saved_filter(
            STATUS_LIST,
            league=self.clean_leagues,
            item=lambda raw: raw if raw in item_names else None,
            status=lambda raw: raw if raw in dict(STATUSES) else None,
            q=clean_text,
            required=lambda raw: raw if raw == "1" else None,
        )
        r_spec, r_state = self.saved_filter(
            STATUS_REVIEWERS_LIST,
            multi=("r_league",),
            clear_param="r_clear",
            r_league=self.clean_leagues,
            r_q=clean_text,
            r_document=lambda raw: raw if raw in r_item_names else None,
            r_status=lambda raw: raw if raw in dict(REVIEW_STATES) else None,
        )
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
        r_rows = narrow(rows, leagues=r_league_ids, item=r_values.get("r_document"))
        reviewer_rows = reviewer_table(
            r_rows, query=r_values.get("r_q", ""), state=r_values.get("r_status")
        )
        reviewer_total = len(
            {p.reviewer for r in rows if r.handed_in for p in r.reviewers if p.expected}
        )
        ctx.update(
            {
                "rows": shown,
                "reviewer_table": reviewer_rows,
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
                **self.filter_bar(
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
        owing = pending_from_rows(r_rows)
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

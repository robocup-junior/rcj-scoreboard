"""The hand-in filter page (P-M7, MAT-10 a, MAT-11 a): one row per team and document, missing
ones included, with status chips, filters and a way to mail the ticked teams. Nothing is sent
from the page: "Mail the selected teams" opens the mail compose page with those teams ticked."""

from collections import defaultdict
from dataclasses import dataclass, field

from django.views.generic import TemplateView

from core.mixins import CapabilityRequiredMixin
from core.models import League, Team
from core.picklists import league_filter_groups
from core.roles import Cap
from core.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.sports import STATUS_LIST, STATUS_REVIEWERS_LIST
from documents.conflicts import conflict_reasons
from documents.models import (
    Document,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Submission,
)
from documents.scope import leagues_for

STATUSES = (
    ("missing", "Missing"),
    ("submitted", "Handed in"),
    ("late", "Handed in late"),
    ("reviewed", "Reviewed"),
)


@dataclass
class ReviewerProgress:
    """One reviewer's part in one team's document: the sections they are assigned (every
    section of a team-less assignment, for this team), how far they are, and any conflict."""

    reviewer: object  # the core.User
    sections: list[str]
    state: str  # "not_started", "in_progress", "submitted" or "skipped" (an unconfirmed conflict)
    answered: int = 0
    total: int = 0
    submitted_at: object = None
    conflict: str = ""
    conflict_confirmed: bool = False

    @property
    def expected(self) -> bool:
        """Whether the reviewer is meant to review this team (a conflict that no host confirmed
        leaves the team out of their work)."""
        return self.state != "skipped"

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

    @property
    def reviewers_expected(self) -> int:
        return sum(1 for r in self.reviewers if r.expected)

    @property
    def reviewers_done(self) -> int:
        return sum(1 for r in self.reviewers if r.state == "submitted")

    @property
    def reviewers_missing(self) -> bool:
        """Handed in, and at least one assigned reviewer has not submitted."""
        return self.status != "missing" and any(r.missing for r in self.reviewers)


def teams_of_item(config, teams_by_league, all_teams):
    """The teams that hand ``config`` in: its league's, or (a row with no league) every team of
    its sport, or every team for a document for everyone (P-M3)."""
    if config.league_id:
        return teams_by_league.get(config.league_id, [])
    return [t for t in all_teams if not config.sport or t.league.league_type == config.sport]


def _is_answered(value) -> bool:
    return value is not None and value != ""


class _ReviewerProgressIndex:
    """Everything the per-reviewer progress of the documents ``configs`` needs, read in four
    queries (assignments, rubric blocks with their questions, reviews, and the teams' conflicts
    per reviewer and league), whatever the number of rows."""

    def __init__(self, configs, teams_by_league, reviews):
        self.teams_by_league = teams_by_league
        self.reviews = reviews  # {(submission pk, user pk): (scores, submitted_at)}
        blocks = ReviewBlock.objects.filter(document__in=configs).prefetch_related("questions")
        self.blocks = {b.pk: b for b in blocks}
        self.block_order = {b.pk: (b.order, b.pk) for b in blocks}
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
        self._conflicts = {}

    def _conflict_of(self, config, user, team) -> str:
        key = (user.pk, config.league_id)
        if key not in self._conflicts:
            self._conflicts[key] = conflict_reasons(
                user, config.league, self.teams_by_league.get(config.league_id, [])
            )
        return "; ".join(self._conflicts[key].get(team.pk, []))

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
            sections = [self.blocks[b].title for b in ordered]
            question_ids = [str(q.pk) for b in ordered for q in self.blocks[b].questions.all()]
            reasons = self._conflict_of(config, user, team)
            confirmed = (config.pk, team.pk, reviewer.pk) in self.confirmed
            scores, submitted_at = self.reviews.get(
                (submission.pk, user.pk) if submission else None, ({}, None)
            )
            answered = sum(1 for q in question_ids if _is_answered(scores.get(q)))
            if reasons and not confirmed:
                state = "skipped"
            elif submitted_at:
                state = "submitted"
            elif answered:
                state = "in_progress"
            else:
                state = "not_started"
            out.append(
                ReviewerProgress(
                    reviewer=user,
                    sections=sections,
                    state=state,
                    answered=answered,
                    total=len(question_ids),
                    submitted_at=submitted_at,
                    conflict=reasons,
                    conflict_confirmed=bool(reasons) and confirmed,
                )
            )
        return out


def submission_rows(tournament, *, with_reviewers=False) -> list[SubmissionRow]:
    """Every (team, document) pair of the tournament for documents that are on: handed in,
    late, or missing. Documents with no league reach every team of their sport.
    ``with_reviewers`` adds each row's per-reviewer progress (``SubmissionRow.reviewers``)."""
    from django.db.models import F

    configs = list(
        Document.objects.on()
        .filter(tournament=tournament)
        .select_related("league__tournament")
        .order_by(F("league__order").asc(nulls_first=True), "league__name", "order", "id")
    )
    teams = {}
    all_teams = []
    for team in (
        Team.objects.filter(league__tournament=tournament).select_related("league").order_by("name")
    ):
        teams.setdefault(team.league_id, []).append(team)
        all_teams.append(team)
    documents = {
        (d.document_id, d.portal.team_id): d
        for d in Submission.objects.filter(document__in=configs).select_related("portal")
    }
    # "Reviewed": at least one reviewer has submitted their review of the hand-in.
    reviews = {
        (submission_id, user_id): (scores, submitted_at)
        for submission_id, user_id, scores, submitted_at in Review.objects.filter(
            submission__document__in=configs
        ).values_list("submission_id", "reviewer_id", "scores", "submitted_at")
    }
    reviewed = {key[0] for key, (_scores, submitted_at) in reviews.items() if submitted_at}
    index = (
        _ReviewerProgressIndex([c for c in configs if c.league_id], teams, reviews)
        if with_reviewers
        else None
    )
    rows = []
    for config in configs:
        for team in teams_of_item(config, teams, all_teams):
            document = documents.get((config.pk, team.pk))
            if document is not None and document.submitted_at:
                status = (
                    "reviewed"
                    if document.pk in reviewed
                    else "late"
                    if document.late
                    else "submitted"
                )
            else:
                status = "missing"
            rows.append(
                SubmissionRow(
                    team=team,
                    config=config,
                    status=status,
                    deadline=(document.deadline if document else None) or config.default_deadline,
                    handed_in_at=document.submitted_at if document else None,
                    reviewers=index.progress(config, team, document)
                    if index and config.league_id
                    else [],
                )
            )
    return rows


def missing_items_by_team(tournament, names=None) -> dict[int, list[str]]:
    """``{team pk: [document names]}`` of the documents each team still has to hand in, for
    documents that are on. ``names`` narrows it to those names (blank: every document). A team
    that has handed in everything is a key with an empty list, so the caller can tell
    "complete" from "has no documents". Reads the same rows as the hand-in filter page."""
    wanted = set(names or ())
    out: dict[int, list[str]] = {}
    for row in submission_rows(tournament):
        missing = out.setdefault(row.team.pk, [])
        if row.status == "missing" and (not wanted or row.config.name in wanted):
            missing.append(row.config.name)
    return out


def handin_mail_status(league) -> dict:
    """What the hub says about a league's hand-in link mail, derived from the mails sent
    (``OutboundEmail`` of type hand-in link): when, to how many teams, and which teams were
    added since (they have no such mail yet)."""
    from core.mail_models import OutboundEmail

    rows = OutboundEmail.objects.filter(
        tournament_id=league.tournament_id,
        kind=OutboundEmail.Kind.HANDIN_LINK,
        team__league=league,
    ).exclude(status=OutboundEmail.Status.ERROR)
    sent_to = set(rows.values_list("team_id", flat=True))
    last = rows.order_by("-created_at").first()
    new = [
        pk for pk in league.teams.order_by("name").values_list("pk", flat=True) if pk not in sent_to
    ]
    return {
        "sent": bool(sent_to),
        "sent_at": last.created_at if last else None,
        "sent_count": len(sent_to),
        "new_teams": new,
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
_STATE_OF = {"submitted": "done", "in_progress": "in_progress", "not_started": "not_started"}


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
        if row.status == "missing":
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


class SubmissionsView(CapabilityRequiredMixin, TemplateView):
    """Two filter bars, each saved per user and sport (``core.saved_filters``): the hand-ins
    (``league``, ``item``, ``status``, ``q``, ``required``) and the reviewers (``r_`` fields).
    Each bar carries the other's choice as hidden inputs, so the URL always names both."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/submissions.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        get = self.request.GET
        sport = get.get("sport") if get.get("sport") in League.Type.values else ""
        leagues = list(
            leagues_for(
                self.request.user, self.tournament, Cap.DOCS_CONFIGURE, sport or None
            ).order_by("order", "name")
        )
        mine = {league.pk for league in leagues}
        rows = [
            r
            for r in submission_rows(self.tournament, with_reviewers=True)
            if r.team.league_id in mine
        ]
        item_names = sorted({r.config.name for r in rows})
        r_item_names = sorted(
            {r.config.name for r in rows if r.reviewers and r.status != "missing"}
        )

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
        reviewer_rows = reviewer_table(
            rows,
            leagues=r_league_ids,
            query=r_values.get("r_q", ""),
            item=r_values.get("r_document"),
            state=r_values.get("r_status"),
        )
        reviewer_total = len(reviewer_table(rows))
        from documents.hub import documents_tabs

        ctx.update(
            {
                "tournament": self.tournament,
                "tabs": documents_tabs(self.tournament, "submissions", sport),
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
                "sport": sport,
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

"""The to-do items of a league's documents: no deadline, no rubric, no reviewers; then the
reviews (a hand-in nobody reviews, one every reviewer has a conflict with, a reviewer who asks to
change a submitted review, reviews still missing shortly before the first day) and the league's
scoring graph (an error, a part that does not count).

The same for every sport (a document belongs to one league), so ``core.setup.todo`` calls this beside
the sport's own provider. Missing hand-ins are not a to-do here (they are the Status page's
"Missing" filter).

Each rule is read where its page reads it: the reviews from the Status page's rows
(``documents.submissions.submission_rows``, without the points), the scoring from the check the
Scoring graph tab counts (``documents.graphs.overall.graph_errors``). Nothing is scored here and
nothing written: a league without a stored graph is left out, and an error that only shows when
the teams' values are worked out is the Ranking page's to tell. A league that has nothing to score
yet is asked about a stored graph that is broken, not about one that is only empty.
"""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from zlib import crc32

from django.db.models import Count, Exists, OuterRef
from django.urls import reverse
from django.utils.http import urlencode

from core.models import League
from core.roles import Cap
from core.rule_graph import model as graph_model
from core.setup.todo import PHASE_SETUP, TodoContext, TodoItem
from core.setup.todo_rules import DOCUMENTS, TodoKind
from documents.models import Document, ReviewBlock, Reviewer

#: The route of a league's Scoring graph editor, by sport (``RankingPageMixin.graph_tab_url``).
_GRAPH_EDITORS = {"rescue": "rescue:ranking_graph_edit", "soccer": "soccer:ranking_graph_edit"}

#: The to-dos of this module with settings (``core.setup.todo_rules``).
KINDS: tuple[TodoKind, ...] = (
    TodoKind("item_deadline", "A document has no deadline", DOCUMENTS, due="the first day"),
    TodoKind("item_rubric", "A document has no rubric", DOCUMENTS, due="the first day"),
    TodoKind(
        "item_reviewers", "Documents to review but no reviewers", DOCUMENTS, due="the first day"
    ),
    TodoKind("unreviewed_handin", "A hand-in has no reviewer", DOCUMENTS, due="the first day"),
    # The next two are ``interviews.todo``'s as well (too few interviewers, an interviewer asks).
    TodoKind(
        "conflict_gap",
        "A conflict leaves a hand-in without a reviewer or a team with too few interviewers",
        DOCUMENTS,
        due="the first day",
    ),
    TodoKind(
        "reopen_asked",
        "A reviewer or interviewer asks to change what they submitted",
        DOCUMENTS,
        since="they asked",
        help="Dismissing the to-do says no.",
    ),
    TodoKind(
        "reviews_missing",
        "Reviews are still missing shortly before the tournament",
        DOCUMENTS,
        due="the first day",
        before=7 * 24 * 60,
        lowest=24 * 60,
        highest=30 * 24 * 60,
    ),
    # Only the sports with a Scoring graph editor have these two.
    TodoKind(
        "scoring_error",
        "The scoring of a league has an error",
        DOCUMENTS,
        due="the first day",
        sports=tuple(_GRAPH_EDITORS),
    ),
    TodoKind(
        "part_not_counted",
        "A part of a league is not connected in its scoring",
        DOCUMENTS,
        due="the first day",
        sports=tuple(_GRAPH_EDITORS),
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
    #: The ids of those documents.
    with_rubric: set = field(default_factory=set)
    # What follows is read by ``load`` only (the hub's prompts do not ask for it).
    #: The Status page's rows of the documents with a rubric, with each reviewer's progress.
    rows: list = field(default_factory=list)
    #: The sentences of what stops the league's scoring graph.
    scoring_errors: list = field(default_factory=list)
    #: ``[(part key, note)]`` of the league's parts that add nothing to its score.
    not_counted: list = field(default_factory=list)


def load(ctx: TodoContext) -> dict[int, LeagueDocuments]:
    """``{league_id: LeagueDocuments}`` for the context's leagues."""
    out = load_for([league.pk for league in ctx.leagues])
    _load_rows(ctx, out)
    _load_scoring(ctx, out)
    return out


def _load_rows(ctx: TodoContext, out) -> None:
    """The Status rows of the leagues that have a rubric and a reviewer, read once for all of
    them and without the points (no scoring). Without a reviewer ``item_reviewers`` asks."""
    from documents.submissions import submission_rows

    leagues = [lg for lg in ctx.leagues if out[lg.pk].reviewable and out[lg.pk].reviewers]
    if not leagues:
        return
    for row in submission_rows(ctx.tournament, leagues, with_reviewers=True, with_points=False):
        data = out[row.config.league_id]
        if row.config.pk in data.with_rubric:
            data.rows.append(row)


def _load_scoring(ctx: TodoContext, out) -> None:
    """The check of each league's stored graph: its errors, and the parts that do not count.
    A league without a stored graph is left out; one without a part is asked only about a graph
    that is broken. The documents and interviews of all those leagues are read at once, so the
    cost does not grow with the leagues."""
    from documents.graphs import adopt, library, overall, templates
    from interviews.models import Interview

    stored = library.stored_graphs(lg for lg in ctx.leagues if lg.league_type in _GRAPH_EDITORS)
    if not stored:
        return
    # What ``parts_of`` and ``templates.made_from`` would read for each league.
    documents, interviews = defaultdict(list), defaultdict(list)
    for document in (
        Document.objects.filter(league_id__in=stored)
        .select_related("type")
        .prefetch_related("review_blocks__questions")
    ):
        documents[document.league_id].append(document)
    for interview in (
        Interview.objects.filter(league_id__in=stored)
        .select_related("template")
        .prefetch_related("review_blocks__questions")
    ):
        interviews[interview.league_id].append(interview)
    for league in ctx.leagues:
        own = stored.get(league.pk)
        if own is None:
            continue
        parts = overall.parts_of(
            league,
            stages=ctx.stages_by_league.get(league.pk, []),
            documents=documents[league.pk],
            interviews=interviews[league.pk],
        )
        made = templates.made_from(league, documents[league.pk], interviews[league.pk])
        data = out[league.pk]
        try:
            graph = adopt.bind(graph_model.read(own.definition), league, parts, made)
        except graph_model.GraphFormatError as error:
            # The sentence of ``overall.graph_and_problem``, which the Ranking page shows.
            data.scoring_errors = [f"The scoring graph cannot be read: {error}"]
            continue
        found = overall.graph_errors(graph)
        wired = overall.result_is_wired(graph)
        if not parts and not wired:
            # Nothing to score yet and nothing wired: the graph a league starts with when the
            # library has none for it. Only what else the check finds is an error.
            results = {node["id"] for node in graph["nodes"] if node["type"] == "result"}
            found = [
                problem
                for problem in found
                if problem.code != "needs-input" or not results.issuperset(problem.nodes)
            ]
        problems = overall.part_problems(graph, parts) if parts else []
        found = [*found, *(problem for problem in problems if problem.level == "error")]
        data.scoring_errors = [problem.message for problem in found]
        if not parts or not wired:
            # No score at all (an error of the check): the notes would say so once per part.
            continue
        # ``part_problems`` has one such note for each part ``counted_keys`` lacks, in this order.
        counted = overall.counted_keys(graph, parts)
        data.not_counted = list(
            zip(
                (part.key for part in parts if part.key not in counted),
                (p.message for p in problems if p.code == "part-not-counted"),
                strict=True,
            )
        )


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
            row.with_rubric.add(document.pk)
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


def _count(n: int, one: str, many: str | None = None) -> str:
    return f"{n} {one if n == 1 else many or one + 's'}"


def oldest_open(ctx: TodoContext, covers, times):
    """The earliest of ``times`` (one per key of ``covers``) whose key is not dismissed: the
    ``since`` of a to-do about several requests, so a request an organizer said no to does not
    bring the next one forward. Every one dismissed: the earliest of all."""
    still = [at for key, at in zip(covers, times, strict=True) if key not in ctx.dismissed]
    return min(still or times)


def _status_url(league: League, slug: str) -> str:
    """The Status page with the reviewers' table narrowed to ``league``."""
    query = urlencode({"sport": league.league_type, "r_league": league.pk})
    return f"{reverse('documents:submissions', kwargs={'slug': slug})}?{query}"


def review_findings(league: League, data: LeagueDocuments, ctx: TodoContext) -> list[dict]:
    """What the reviews of a league's hand-ins need, from the Status page's rows. A team that has
    not handed in raises nothing: there is nothing to review yet."""
    from documents.submissions import pending_from_rows

    slug, code = ctx.tournament.slug, league.abbrev
    prefix = f"league:{league.pk}"
    handed_in = [row for row in data.rows if row.handed_in]
    out = []

    def add(step, title, hint, url, covers=(), *, required=True, due=ctx.event_start, since=None):
        key = f"{prefix}:{step}" + (
            ":documents" if step in ("conflict_gap", "reopen_asked") else ""
        )
        out.append(
            {
                "key": key,
                "title": title,
                "hint": hint,
                "url": url,
                "required": required,
                "step": step,
                "covers": tuple(covers),
                "due": due,
                "since": since,
            }
        )

    def keys(step, rows):
        return [f"{prefix}:{step}:{row.config.pk}:{row.team.pk}" for row in rows]

    reviewers_url = reverse("documents:reviewers", kwargs={"slug": slug})
    if alone := [row for row in handed_in if not row.reviewers]:
        n = len(alone)
        add(
            "unreviewed_handin",
            f"{_count(n, 'hand-in')} in {code} {'has' if n == 1 else 'have'} no reviewer",
            "Assign reviewers on the Reviewers tab.",
            reviewers_url,
            keys("unreviewed_handin", alone),
        )
    if gaps := [row for row in handed_in if row.reviewers and not row.reviewers_expected]:
        add(
            "conflict_gap",
            f"{_count(len(gaps), 'hand-in')} in {code}: every reviewer has a conflict",
            "Assign another reviewer on the Reviewers tab, or confirm or clear the conflict.",
            reviewers_url,
            keys("conflict_gap", gaps),
        )
    # A request ends only when an organizer reopens the review, which takes its submission time
    # away: the time tells one request from the next, so a dismissed one does not hide a later one.
    asked = [
        (row, progress)
        for row in handed_in
        for progress in row.reviewers
        if progress.reopen_requested
    ]
    if asked:
        n = len({progress.reviewer.pk for _row, progress in asked})
        covers = [
            f"{prefix}:reopen_asked:{row.config.pk}:{row.team.pk}:{progress.reviewer.pk}"
            f":{int(progress.submitted_at.timestamp())}"
            for row, progress in asked
        ]
        add(
            "reopen_asked",
            f"{_count(n, 'reviewer')} {'asks' if n == 1 else 'ask'} to change a submitted "
            f"review in {code}",
            "Reopen it on the Status page; dismiss to say no.",
            _status_url(league, slug),
            covers,
            required=False,
            due=None,
            since=oldest_open(
                ctx, covers, [progress.reopen_requested_at for _row, progress in asked]
            ),
        )
    if ctx.now >= ctx.event_start - ctx.rules.before("reviews_missing", league):
        n = sum(len(owed) for owed in pending_from_rows(handed_in).values())
        if n:
            add(
                "reviews_missing",
                f"{_count(n, 'review')} in {code} {'is' if n == 1 else 'are'} still missing",
                "Remind the reviewers from the Status page.",
                _status_url(league, slug),
                required=False,
            )
    return out


def scoring_findings(
    league: League, data: LeagueDocuments, slug: str, dismissed=frozenset()
) -> list[dict]:
    """What the check of the league's scoring graph found: one item when it has an error, and one
    for each part that does not count (so a part left out on purpose is dismissed alone).
    ``dismissed``: the dismissed keys, so the hint names an error nobody has dismissed."""
    if not (data.scoring_errors or data.not_counted):
        return []
    url = reverse(_GRAPH_EDITORS[league.league_type], kwargs={"slug": slug, "league": league.pk})
    out = []
    if data.scoring_errors:
        # One key per error: dismissing one does not hide a later, different one.
        keys = {
            f"league:{league.pk}:scoring_error:{crc32(message.encode()):08x}": message
            for message in data.scoring_errors
        }
        out.append(
            {
                "key": f"league:{league.pk}:scoring_error",
                "title": f"The scoring of {league.abbrev} has an error",
                "hint": next(
                    (message for key, message in keys.items() if key not in dismissed),
                    data.scoring_errors[0],
                ),
                "covers": tuple(keys),
                "url": url,
                "required": True,
                "step": "scoring_error",
            }
        )
    for key, note in data.not_counted:
        out.append(
            {
                "key": f"league:{league.pk}:part_not_counted:{key}",
                "title": f"{league.abbrev}: {note}",
                "hint": (
                    "Connect it on the Scoring graph tab, or dismiss this when it is left out "
                    "on purpose."
                ),
                "url": url,
                "required": False,
                "step": "part_not_counted",
            }
        )
    return out


def items(league: League, ctx: TodoContext) -> list[TodoItem]:
    data = ctx.data.get("documents", {}).get(league.pk)
    if data is None:
        return []
    slug = ctx.tournament.slug
    later = [
        ctx.item(
            league=league,
            stage=None,
            phase=PHASE_SETUP + 6,
            cap=Cap.DOCS_CONFIGURE,
            done=False,
            **finding,
        )
        for finding in review_findings(league, data, ctx)
    ] + [
        ctx.item(
            league=league,
            stage=None,
            phase=PHASE_SETUP + 7,
            cap=Cap.LEAGUE_CONFIGURE,
            due=ctx.event_start,
            done=False,
            **finding,
        )
        for finding in scoring_findings(league, data, slug, ctx.dismissed)
    ]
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
        for finding in findings(league, data, slug)
    ] + later

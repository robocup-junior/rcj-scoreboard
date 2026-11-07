"""Soccer materials setup (#402): the per-tournament hub and the per-material config page.

The same document system as Rescue's (``documents.submit``) with a material kind per config:
the host sets, per league and material, whether it is required, optional or off, how it is
handed in, the deadline and the late rule, the rubric and its points.
"""

import json
import uuid
from decimal import Decimal
from types import SimpleNamespace

from django import forms
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.db.models import Count, F, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core import wizard
from core.archive import lock_tournament, locks_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League, Team
from core.richtext import sanitize_host_html
from core.roles import Cap, Sport
from core.widgets import league_label
from documents.conflicts import RULES
from documents.deadlines import AOE_VALUE, deadline_text, zone_choices, zone_tz
from documents.forms import RescueDocumentConfigForm
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    Document,
    MaterialsSeeded,
    Review,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    Submission,
    SubmissionVersion,
    document_config_for,
    get_or_create_document_config,
    items_for_team,
)
from documents.portal import get_or_create_team_profile, team_portal_url
from documents.review import review_path, sync_review_blocks
from documents.submissions import submission_rows, teams_of_item
from documents.submit import CABINET_LINK_RE, _builder_can_load, _require_rescue_league
from soccer.materials import CATALOGUE, STANDARD, blocks_for, deadline_shortcuts, load_template

# ---------------------------------------------------------------------------
# Host: tournament-wide document admin hub
# ---------------------------------------------------------------------------


class RescueDocumentAdminHubView(CapabilityRequiredMixin, TemplateView):
    """Tournament-wide document-admin hub -- the CMS's ``/admin/:id/
    documents`` equivalent (source: ``rcj-rescue-cms-1/views/document/
    admin.pug``): one screen listing every Rescue league with its
    document-submission status (config/enabled, teams with a saved
    answer, reviewers assigned, teams with a submitted review) and a
    direct link into each league's Config / Team access / Reviewers /
    Review queue sub-screens.

    Reachable from the Rescue landing page's Common row. Document config
    itself is genuinely per-league (``Document`` is a League
    ``OneToOne``, unlike Survey/Reservation which are tournament-wide via
    M2M targeting) -- so unlike those two, there is no single tournament-
    wide config to land on, and without this hub the only way to reach
    any of the per-league document screens was drilling into that
    league's own page first. This hub is the fix: the CMS-equivalent
    single entry point, not a replacement for the per-league pages
    (``RescueDocumentConfigView`` and friends below still own the actual
    functionality; this view is read-only, pure aggregation)."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.RESCUE

    template_name = "rescue/document_admin.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(
            self.tournament.leagues.filter(league_type=League.Type.RESCUE).order_by("order", "name")
        )
        configs_by_league = {
            c.league_id: c
            for c in Document.objects.filter(league__in=leagues, kind=Document.Kind.DOCUMENT)
        }
        rows = []
        for league in leagues:
            reviewed_count = (
                Review.objects.filter(
                    submission__portal__team__league=league, submitted_at__isnull=False
                )
                .values("submission")
                .distinct()
                .count()
            )
            rows.append(
                {
                    "league": league,
                    "config": configs_by_league.get(league.id),
                    "team_count": league.teams.count(),
                    "submitted_count": Submission.objects.filter(
                        portal__team__league=league,
                        document__kind=Document.Kind.DOCUMENT,
                    )
                    .exclude(answers={})
                    .count(),
                    "reviewer_count": Reviewer.objects.filter(league=league).count(),
                    "reviewed_count": reviewed_count,
                }
            )
        ctx.update({"tournament": self.tournament, "rows": rows})
        return ctx


class RescueDocumentConfigView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """League-scoped host builder for Document. See this
    module's docstring's "Host config builder note" for the visual
    block/question builder's scope."""

    required_caps = Cap.DOCS_CONFIGURE

    template_name = "rescue/document_config.html"

    def _get_or_create_config(self):
        league = _require_rescue_league(self.league)
        config = get_or_create_document_config(league, self.tournament)
        return league, config

    def _existing_config(self):
        """The saved config, or unsaved defaults when there is none (an archived first read)."""
        league = _require_rescue_league(self.league)
        config = document_config_for(league) or (
            Document(league=league, tournament=self.tournament)
        )
        return league, config

    def _form_class(self):
        from documents.forms import RescueDocumentConfigForm

        return getattr(self, "form_class", None) or RescueDocumentConfigForm

    def _redirect(self, league):
        return redirect("rescue:document_config", slug=self.tournament.slug, abbrev=league.abbrev)

    def get(self, request, *args, **kwargs):
        if self.tournament.is_archived:
            # An archived tournament takes no writes, so the first visit must not create the
            # row: show the saved config, or the defaults when there is none, read-only.
            league, config = self._existing_config()
        else:
            league, config = self._get_or_create_config()
        form = self._form_class()(instance=config, tournament=self.tournament)
        return render(request, self.template_name, self._context(league, config, form))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        league, config = self._get_or_create_config()
        form = self._form_class()(request.POST, instance=config, tournament=self.tournament)
        if form.is_valid():
            form.save()
            messages.success(request, "Document config saved.")
            return self._redirect(league)
        return render(request, self.template_name, self._context(league, config, form), status=400)

    def _context(self, league, config, form):
        # Seed the builder from the submitted blocks on an invalid POST so a
        # failed save does not discard the host's unsaved edits. JSON the
        # builder cannot load falls back to the saved blocks: the builder
        # would start empty, and saving that empty builder writes `[]`.
        # The submitted text then reopens in the raw JSON editor so the host
        # can fix it instead of retyping it. A save made from the raw editor
        # (``blocks_editor=json``, set by the builder's submit handler) also
        # reopens there even when the builder could load it: the builder
        # keeps only the keys it models, so loading would silently drop
        # any extra keys the host typed on the next save.
        builder_blocks = config.blocks
        raw_blocks_json = None
        if not form.is_bound and not _builder_can_load(config.blocks):
            # Saved blocks the builder cannot read open in the raw editor, not as a blank
            # builder whose next save would write ``[]`` (V4-23).
            raw_blocks_json = json.dumps(config.blocks, indent=2)
        if form.is_bound:
            raw = form.data.get("blocks_json") or ""
            try:
                # Parse like ``clean_blocks_json``: blank means no blocks.
                submitted = json.loads(raw.strip() or "[]")
            except json.JSONDecodeError:
                submitted = None
            from_raw_editor = form.data.get("blocks_editor") == "json"
            if not from_raw_editor and _builder_can_load(submitted):
                builder_blocks = submitted
            else:
                raw_blocks_json = raw
        return {
            "tournament": self.tournament,
            "league": league,
            "config": config,
            "form": form,
            "builder_blocks": builder_blocks,
            "read_only": self.tournament.is_archived,
            "raw_blocks_json": raw_blocks_json,
            "hub_url": reverse("rescue:document_admin", kwargs={"slug": self.tournament.slug}),
            "teams_url": reverse(
                "rescue:document_config_teams", kwargs={"slug": self.tournament.slug}
            )
            + (f"?league={league.abbrev}" if league is not None else ""),
        }


# ---------------------------------------------------------------------------
# Host: per-team document access/state
# ---------------------------------------------------------------------------


class RescueTeamDocumentListView(CapabilityRequiredMixin, TemplateView):
    """Every team across every Rescue league in the tournament with its
    document-submission state (enabled/public/deadline/penalty), each row
    a single-row-edit form (mirrors ``RescueRunEditView``'s edit-then-
    redirect-back shape, but without a dedicated per-team URL: the row to
    update is discriminated by a ``team_pk`` POST field on this same list
    URL, mirroring ``CabinetFolderView``'s delete-vs-upload
    discrimination), plus a copy-able portal link per team.

    Promoted from a per-league screen to one tournament-wide table
    (feature request: "team access [should be] a general config that
    shows a screen with all teams at once, including all leagues").
    Filterable by league and searchable by team name entirely
    client-side (``static/js/rescue_team_access_filter.js``, live on
    every keystroke/select change, no server round-trip -- feature
    request: "I dont want to click the filter button every time"): the
    view always renders every team, and ``?league=<abbrev>``/``?q=...``
    only seed the filter controls' *initial* value (for a deep link,
    e.g. from the per-league Document config page, and as the no-JS
    fallback -- with JS disabled the ``<form method="get">`` still
    round-trips and the empty-state text still reads correctly, since
    every team is always in the response regardless; only the pre-
    filled control values differ from a bare visit)."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.RESCUE

    template_name = "rescue/document_teams.html"

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        team = get_object_or_404(
            Team,
            pk=request.POST.get("team_pk"),
            league__tournament=self.tournament,
            league__league_type=League.Type.RESCUE,
        )
        # Lazily create the profile the first time a host touches this
        # team's document access -- do not require pre-created profiles.
        profile = get_or_create_team_profile(team)
        config = get_or_create_document_config(team.league, self.tournament)
        document, _created = Submission.objects.get_or_create(portal=profile, document=config)
        form = self._row_form(team, document, data=request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated document access for {team.name}.")
            return redirect(self._list_url())
        # Every row has the same fields, so name the team in the summary
        # links. Relabel the cached bound fields: is_valid() already built them.
        for bound_field in form:
            bound_field.label = f"{team.name} \u00b7 {bound_field.label}"
        return render(
            request,
            self.template_name,
            self._context(error_team_pk=team.pk, error_form=form),
            status=400,
        )

    def _list_url(self):
        url = reverse("rescue:document_config_teams", kwargs={"slug": self.tournament.slug})
        query = self.request.GET.urlencode()
        return f"{url}?{query}" if query else url

    def _row_form(self, team, document, data=None):
        from documents.forms import RescueTeamDocumentForm

        # One form per row on a single page: per-row ids keep them unique
        # and let the "Not saved" summary link to the failing row's input.
        form = RescueTeamDocumentForm(
            data, instance=document, tournament=self.tournament, auto_id=f"id_team{team.pk}_%s"
        )
        # HTML5 form="..." attribute lets each row's inputs live inside the
        # <table> while submitting to a same-named empty <form> placed
        # outside it -- valid markup for "one form per table row" without
        # nesting <form> inside <tr>. See document_teams.html.
        form_id = f"doc-row-{team.pk}"
        for field in form.fields.values():
            field.widget.attrs["form"] = form_id
        return form

    def _context(self, error_team_pk=None, error_form=None):
        leagues = list(
            self.tournament.leagues.filter(league_type=League.Type.RESCUE).order_by("order", "name")
        )
        selected_leagues = [x.strip() for x in self.request.GET.getlist("league") if x.strip()]
        # One league keeps the single-value key the no-JS fallback always had.
        selected_league = selected_leagues[0] if len(selected_leagues) == 1 else ""
        q = (self.request.GET.get("q") or "").strip()

        teams = (
            Team.objects.filter(league__in=leagues)
            .select_related("league", "portal")
            .order_by("league__order", "league__name", "name")
        )

        documents_by_team = {
            d.portal.team_id: d
            for d in Submission.objects.filter(
                portal__team__league__in=leagues, document__kind=Document.Kind.DOCUMENT
            ).select_related("portal")
        }
        # Archived: link only existing portals; minting a profile here would write.
        archived = self.tournament.is_archived
        rows = []
        for team in teams:
            document = documents_by_team.get(team.pk)
            if error_team_pk == team.pk:
                form = error_form
            else:
                form = self._row_form(team, document or Submission(portal_id=None))
            rows.append(
                {
                    "team": team,
                    "league": team.league,
                    "document": document,
                    "form": form,
                    "portal_url": (
                        None
                        if archived and not hasattr(team, "portal")
                        else team_portal_url(self.request, team)
                    ),
                }
            )
        return {
            "tournament": self.tournament,
            "error_form": error_form,
            "leagues": leagues,
            "selected_league": selected_league,
            "selected_leagues": selected_leagues,
            "league_pick": [(lg.abbrev, league_label(lg)) for lg in leagues],
            "q": q,
            "rows": rows,
        }


def rubric_payload(template: dict) -> list[dict]:
    """A rubric template as the review builder's payload (``sync_review_blocks``).

    The integer scale spans the lowest to the highest level, so a level's points are valid
    scores wherever the plain scale is still read."""
    blocks = []
    for block in template["blocks"]:
        questions = []
        for question in block["questions"]:
            points = [level["points"] for level in question["levels"]]
            questions.append(
                {
                    "client_key": question["client_key"],
                    "title": question["title"],
                    "description": question.get("description", ""),
                    "scale_least": min(points),
                    "scale_most": max(points),
                    "required": True,
                    "levels": question["levels"],
                    "bonus": bool(question.get("bonus")),
                }
            )
        blocks.append(
            {
                "client_key": block["client_key"],
                "title": block["title"],
                "weight": block.get("weight", 1),
                "questions": questions,
            }
        )
    return blocks


def _free_name(league, name):
    """``name``, or ``name (2)``, ``name (3)`` ... when the league already has an item of that
    name (a custom item called "Poster" must not block the Poster template)."""
    taken = set(Document.objects.filter(league=league).values_list("name", flat=True))
    candidate, n = name, 1
    while candidate in taken:
        n += 1
        candidate = f"{name} ({n})"
    return candidate


@transaction.atomic
def seed_item(league, template_key, tournament=None, deadline=None):
    """``(config, created)``: the league's row filled from the template ``template_key``
    (``soccer.materials.CATALOGUE``), created when the league has no row of that template.
    Seeding twice therefore gives a second row only when the first was deleted. An existing row
    is never touched. ``deadline`` is the hand-in deadline a new row starts with."""
    spec = CATALOGUE[template_key]
    template = load_template(template_key)
    existing = Document.objects.filter(league=league, template_key=template_key).first()
    if existing is not None:
        return existing, False
    config = Document.objects.create(
        league=league,
        tournament=tournament or league.tournament,
        kind=Document.Kind.ITEM,
        name=_free_name(league, spec.label),
        template_key=template_key,
        enabled=spec.requirement != Document.Requirement.OFF,
        requirement=spec.requirement,
        hand_in=spec.hand_in,
        file_formats=list(spec.file_formats),
        max_file_mb=spec.max_file_mb,
        default_deadline=deadline,
        late_policy=Document.LatePolicy.ACCEPT_LATE,
        counts_toward_ranking=spec.counts_toward_ranking,
        ranking_points=spec.ranking_points,
        score_mode=Document.ScoreMode.ABSOLUTE,
        scoring={**template["scoring"], **({"unscored": True} if spec.unscored else {})},
        order=spec.order,
        blocks=blocks_for(template_key, spec.hand_in),
    )
    sync_review_blocks(league, rubric_payload(template), config=config)
    return config, True


#: Kept so callers that only want "make sure it exists" read naturally.
ensure_material = seed_item


def ensure_soccer_materials(league) -> int:
    """Create every missing standard item of ``league``; returns how many were created."""
    return sum(seed_item(league, key)[1] for key in STANDARD)


def standard_items_text() -> list[str]:
    """What "Use the standard items" adds, one phrase per item with its numbers (MAT-C): ``Poster
    (required, file pdf/png/jpg 20 MB, 5 pts)``."""
    out = []
    for spec in STANDARD.values():
        hand_in = spec.hand_in
        if spec.hand_in == Document.HandIn.FILE:
            if spec.file_formats:
                hand_in += " " + "/".join(spec.file_formats)
            if spec.max_file_mb:
                hand_in += f" {spec.max_file_mb} MB"
        if spec.unscored:
            points = "unscored"
        elif spec.counts_toward_ranking:
            points = f"{spec.ranking_points} pt" + ("" if spec.ranking_points == 1 else "s")
        else:
            points = "review only"
        out.append(f"{spec.label} ({spec.requirement}, {hand_in}, {points})")
    return out


def templates_not_yet_in(league) -> list[dict]:
    """The templates "Add item" offers: one entry per catalogue template the league has no row
    of yet, with the defaults it would start with. Nothing here creates anything."""
    if league.league_type != League.Type.SOCCER:
        return []
    existing = set(
        Document.objects.filter(league=league)
        .exclude(kind=Document.Kind.DOCUMENT)
        .values_list("template_key", flat=True)
    )
    requirements = dict(Document.Requirement.choices)
    hand_ins = dict(Document.HandIn.choices)
    return [
        {
            "key": key,
            "label": spec.label,
            "requirement": requirements.get(spec.requirement, spec.requirement),
            "hand_in": hand_ins.get(spec.hand_in, spec.hand_in),
            "points": spec.ranking_points
            if spec.counts_toward_ranking and not spec.unscored
            else None,
        }
        for key, spec in STANDARD.items()
        if key not in existing
    ]


def use_standard_items(league) -> int:
    """The "Use the standard items" button (P-M1'): gives a soccer league the standard items as
    rows. Nothing seeds a league on its own any more. Items the league has are never touched,
    so pressing twice adds nothing; an item the host deleted comes back when the button is
    pressed again. Each new row is linked by ``shared_key`` to the rows of the same template in
    the tournament's other leagues (MAT-22 a). Returns how many rows were created. The
    tournament row is locked first, so an archive that lands meanwhile refuses."""
    if league.league_type != League.Type.SOCCER:
        return 0
    with transaction.atomic():
        lock_tournament(league.tournament_id)
        MaterialsSeeded.objects.get_or_create(league=league)
        created = 0
        for key in STANDARD:
            config, fresh = seed_item(league, key)
            if fresh:
                created += 1
                link_shared(config)
        return created


def link_shared(config):
    """Give ``config`` and the rows of the same template in the tournament's other leagues one
    ``shared_key`` (the existing one when any has it), so they read as one item created
    together. A custom row (no template) is never linked."""
    if not config.template_key:
        return
    others = list(
        Document.objects.filter(
            tournament_id=config.tournament_id,
            template_key=config.template_key,
            kind=Document.Kind.ITEM,
            league__isnull=False,
        ).exclude(pk=config.pk)
    )
    if not others:
        return
    key = next((o.shared_key for o in others if o.shared_key), None) or uuid.uuid4()
    for row in [config, *others]:
        if row.shared_key != key:
            row.shared_key = key
            row.save(update_fields=["shared_key"])


#: The fields a template governs (P-M1'), as ``Document`` attribute names.
TEMPLATE_FIELDS = {
    "requirement": "Requirement",
    "hand_in": "Hand-in",
    "file_formats": "File formats",
    "max_file_mb": "Largest file",
    "ranking_points": "Points",
    "counts_toward_ranking": "Counts toward the ranking",
    "score_mode": "Scoring",
    "late_policy": "Late hand-ins",
    "rubric": "Rubric",
    "blocks": "Hand-in form",
    "description": "Description",
}


def _template_values(config) -> dict:
    """What ``seed_item`` would give a row of ``config``'s template, per ``TEMPLATE_FIELDS``."""
    spec = STANDARD[config.template_key]
    template = load_template(config.template_key)
    return {
        "requirement": spec.requirement,
        "hand_in": spec.hand_in,
        "file_formats": list(spec.file_formats),
        "max_file_mb": spec.max_file_mb,
        "ranking_points": Decimal(spec.ranking_points) if spec.ranking_points is not None else None,
        "counts_toward_ranking": spec.counts_toward_ranking,
        "score_mode": Document.ScoreMode.ABSOLUTE,
        "late_policy": Document.LatePolicy.ACCEPT_LATE,
        "rubric": _rubric_signature(rubric_payload(template)),
        "blocks": blocks_for(config.template_key, spec.hand_in),
        "description": "",
    }


def _rubric_signature(payload) -> list:
    """A comparable form of a rubric tree (the payload of ``sync_review_blocks``)."""
    return [
        (
            b["client_key"],
            b["title"],
            Decimal(str(b.get("weight", 1))),
            [
                (
                    q["client_key"],
                    q["title"],
                    int(q["scale_least"]),
                    int(q["scale_most"]),
                    json.dumps(q.get("levels") or None, sort_keys=True),
                    bool(q.get("bonus")),
                )
                for q in b.get("questions", [])
            ],
        )
        for b in payload
    ]


def _row_values(config) -> dict:
    rubric = []
    for block in config.review_blocks.order_by("order", "id"):
        rubric.append(
            {
                "client_key": block.client_key,
                "title": block.title,
                "weight": block.weight,
                "questions": [
                    {
                        "client_key": q.client_key,
                        "title": q.title,
                        "scale_least": q.scale_least,
                        "scale_most": q.scale_most,
                        "levels": q.levels,
                        "bonus": q.bonus,
                    }
                    for q in block.questions.order_by("order", "id")
                ],
            }
        )
    return {
        "requirement": config.requirement,
        "hand_in": config.hand_in,
        "file_formats": list(config.file_formats or []),
        "max_file_mb": config.max_file_mb,
        "ranking_points": config.ranking_points,
        "counts_toward_ranking": config.counts_toward_ranking,
        "score_mode": config.score_mode,
        "late_policy": config.late_policy,
        "rubric": _rubric_signature(rubric),
        "blocks": config.blocks,
        "description": config.description or "",
    }


def template_diff(config) -> list[str]:
    """The keys of ``TEMPLATE_FIELDS`` in which ``config`` differs from its template; empty for
    a custom row (no template) and for a row right after seeding."""
    if config.template_key not in STANDARD:
        return []
    want, have = _template_values(config), _row_values(config)
    return [key for key in TEMPLATE_FIELDS if want[key] != have[key]]


@transaction.atomic
def reset_to_template(config) -> list[str]:
    """Put every template-governed field of ``config`` back to the template; the name, the
    deadline, the scope and the teams' hand-ins stay. Returns the labels of the fields that
    changed (what the confirmation named)."""
    changed = template_diff(config)
    if not changed:
        return []
    spec = STANDARD[config.template_key]
    template = load_template(config.template_key)
    want = _template_values(config)
    for key in changed:
        if key == "rubric":
            continue
        setattr(config, key, want[key])
    if "rubric" in changed:
        sync_review_blocks(config.league, rubric_payload(template), config=config)
    scoring = dict(config.scoring or {})
    scoring.update(template["scoring"])
    scoring.pop("unscored", None)
    if spec.unscored:
        scoring["unscored"] = True
    config.scoring = scoring
    config.enabled = config.requirement != Document.Requirement.OFF
    config.save()
    return [TEMPLATE_FIELDS[key] for key in changed]


def _name_taken(league, name, *, exclude_pk=None, tournament=None):
    """Whether ``league`` already has an item called ``name``. With no league (an item for
    everyone or for one sport) it is the tournament's league-less items that count."""
    if league is None:
        qs = Document.objects.filter(tournament=tournament, league__isnull=True, name__iexact=name)
    else:
        qs = Document.objects.filter(league=league, name__iexact=name)
    return qs.exclude(pk=exclude_pk).exists() if exclude_pk else qs.exists()


#: The two groups above the leagues on the Items tab (P-M3): who they reach, their title and the
#: line under it. ``sport`` is what ``Document.sport`` holds for their items.
WIDE_GROUPS = (
    ("everyone", "", "Everyone", "Items every team hands in, all sports. Unscored items only."),
    (
        "soccer",
        League.Type.SOCCER,
        "All soccer teams",
        "Items every soccer team hands in. Unscored items only.",
    ),
)
WIDE_SPORTS = {key: sport for key, sport, _title, _sub in WIDE_GROUPS}


def award_vote_blocks() -> list[dict]:
    """The questions of the community award vote: a choice question (one team, no options yet:
    the host imports them) and an optional "Why?" (MAT-21 b, MAT-26 a)."""
    return [
        {
            "block_id": "vote",
            "title": "Community award vote",
            "questions": [
                {
                    "question_id": "team",
                    "type": "choice",
                    "title": "Which team deserves the community award?",
                    "required": True,
                    "options": [],
                    "max_choices": 1,
                    "exclude_own_team": True,
                },
                {"question_id": "why", "type": "input", "title": "Why?", "required": False},
            ],
        }
    ]


#: Templates the Everyone group offers ("Add item"): ``{key: (blocks function, description)}``.
WIDE_TEMPLATES = {
    "community_award": (
        award_vote_blocks,
        "<p>Vote for the team that helped others most this weekend.</p>",
    ),
}


def wide_templates_not_yet_in(tournament) -> list[dict]:
    """The templates the Everyone group's "Add item" offers: those of ``WIDE_TEMPLATES`` the
    tournament has no row of yet."""
    have = set(
        Document.objects.filter(tournament=tournament, league__isnull=True).values_list(
            "template_key", flat=True
        )
    )
    return [
        {"key": key, "label": CATALOGUE[key].label} for key in WIDE_TEMPLATES if key not in have
    ]


@transaction.atomic
def seed_wide_item(tournament, template_key, name=None):
    """The item of the template ``template_key`` for everyone (an unscored item with no
    rubric), as ``(config, created)``; an existing row of that template is returned as is."""
    spec = CATALOGUE[template_key]
    existing = Document.objects.filter(
        tournament=tournament, league__isnull=True, template_key=template_key
    ).first()
    if existing is not None:
        return existing, False
    blocks_for_template, description = WIDE_TEMPLATES[template_key]
    config = Document.objects.create(
        league=None,
        sport="",
        tournament=tournament,
        kind=Document.Kind.ITEM,
        name=name or spec.label,
        description=description,
        template_key=template_key,
        enabled=spec.requirement != Document.Requirement.OFF,
        requirement=spec.requirement,
        hand_in=spec.hand_in,
        late_policy=Document.LatePolicy.ACCEPT_LATE,
        score_mode=Document.ScoreMode.ABSOLUTE,
        scoring={"unscored": True},
        order=spec.order,
        blocks=blocks_for_template(),
    )
    return config, True


def create_wide_item(tournament, name, sport=""):
    """An item made from scratch for everyone (``sport`` blank) or for one sport: like a blank
    league item, and always unscored."""
    return Document.objects.create(
        league=None,
        sport=sport,
        tournament=tournament,
        kind=Document.Kind.ITEM,
        name=name,
        enabled=True,
        requirement=Document.Requirement.OPTIONAL,
        hand_in=Document.HandIn.FORM,
        late_policy=Document.LatePolicy.ACCEPT_LATE,
        score_mode=Document.ScoreMode.ABSOLUTE,
        scoring={"unscored": True},
        order=1000 + Document.objects.filter(tournament=tournament, league__isnull=True).count(),
        blocks=blocks_for("", Document.HandIn.FORM, name),
    )


@transaction.atomic
def create_blank_item(league, name, tournament=None):
    """An item made from scratch: optional, an online form with one text question, not scored,
    no rubric. The host shapes it on its settings page."""
    return Document.objects.create(
        league=league,
        tournament=tournament or league.tournament,
        kind=Document.Kind.ITEM,
        name=name,
        enabled=True,
        requirement=Document.Requirement.OPTIONAL,
        hand_in=Document.HandIn.FORM,
        late_policy=Document.LatePolicy.ACCEPT_LATE,
        score_mode=Document.ScoreMode.ABSOLUTE,
        scoring={"unscored": True},
        order=1000 + Document.objects.filter(league=league).count(),
        blocks=blocks_for("", Document.HandIn.FORM, name),
    )


def team_deadline_text(team, tournament) -> str:
    """``${deadline}`` of the hand-in mails: the earliest deadline of the team's league's items
    that are on, in the zone it was set in; a plain sentence part when none has one."""
    from documents.deadlines import deadline_text

    configs = [c for c in items_for_team(team, on=True) if c.default_deadline]
    if not configs:
        return "the date the organizers gave you"
    earliest = min(configs, key=lambda c: c.default_deadline)
    return deadline_text(earliest.default_deadline, earliest.deadline_zone, tournament)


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


def parse_deadline(tournament, raw):
    """``(deadline, ok)``: the ``datetime-local`` text ``raw`` read in the tournament's time
    zone. Blank is ``(None, True)`` (no deadline); unreadable text is ``(None, False)``."""
    from datetime import datetime

    from core.models import tournament_tz

    raw = (raw or "").strip()
    if not raw:
        return None, True
    for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(raw, fmt).replace(tzinfo=tournament_tz(tournament)), True
        except ValueError:
            continue
    return None, False


def _is_on(config) -> bool:
    return config.enabled and config.requirement != Document.Requirement.OFF


def _require_soccer_league(league):
    if league.league_type != League.Type.SOCCER:
        raise Http404
    return league


def materials_tabs(tournament, active):
    """The tab bar of the materials area (MAT-C): Items, Hand-ins by team, Mail texts,
    Reviewers, Shared files."""
    slug = tournament.slug
    tabs = [
        ("items", "Items", reverse("materials:hub", kwargs={"slug": slug})),
        (
            "submissions",
            "Hand-ins by team",
            reverse("materials:submissions", kwargs={"slug": slug}),
        ),
        ("mail_texts", "Mail texts", reverse("materials:mail_texts", kwargs={"slug": slug})),
        ("reviewers", "Reviewers", reverse("materials:reviewers", kwargs={"slug": slug})),
        ("files", "Shared files", reverse("materials:cabinet_browse", kwargs={"slug": slug})),
    ]
    return [{"key": k, "label": label, "url": url, "active": k == active} for k, label, url in tabs]


def hand_in_text(config) -> str:
    """``File · pdf, png · 20 MB``: how an item is handed in, in one line."""
    parts = [config.get_hand_in_display()]
    if config.hand_in == Document.HandIn.FILE:
        if config.file_formats:
            parts.append(", ".join(config.file_formats))
        if config.max_file_mb:
            parts.append(f"{config.max_file_mb} MB")
    return " \u00b7 ".join(parts)


def _deadline_date(config, tournament) -> str:
    """The item's deadline as a ``YYYY-MM-DD`` date in the zone it was set in ("" for none)."""
    from django.utils import timezone

    if not config.default_deadline:
        return ""
    return f"{timezone.localtime(config.default_deadline, zone_tz(config.deadline_zone, tournament)):%Y-%m-%d}"


def _zone_value(zone, tournament) -> str:
    """The value the zone list uses for a stored zone: blank means the tournament's own."""
    from core.models import tournament_tz

    return zone or tournament_tz(tournament).key


def _stored_zone(zone, tournament) -> str:
    from core.models import tournament_tz

    return "" if zone == tournament_tz(tournament).key else zone


def _local_deadline(date_text, time_text, zone, tournament):
    """The aware datetime for a posted date and time read in ``zone``; ``None`` when unreadable."""
    from datetime import datetime

    try:
        naive = datetime.strptime(f"{date_text} {time_text or '23:59'}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return naive.replace(tzinfo=zone_tz(_stored_zone(zone, tournament), tournament))


class MaterialsTabMixin(CapabilityRequiredMixin):
    """The capability and the tab bar every tab of the materials area shares."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.SOCCER
    active_tab = "items"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tabs"] = materials_tabs(self.tournament, self.active_tab)
        ctx["tournament"] = self.tournament
        return ctx


class MaterialsHubView(MaterialsTabMixin, TemplateView):
    """The Items tab (MAT-C): one block per soccer league with its prompts, its table and its
    mail strip, and the deadline bar that sets one deadline on the ticked rows."""

    template_name = "materials/hub.html"

    def _leagues(self):
        return list(
            self.tournament.leagues.filter(league_type=League.Type.SOCCER).order_by("order", "name")
        )

    def get_context_data(self, **kwargs):
        from core.models import tournament_tz

        ctx = super().get_context_data(**kwargs)
        leagues = self._leagues()
        configs_by_league = {}
        for c in Document.objects.filter(league__in=leagues).exclude(kind=Document.Kind.DOCUMENT):
            configs_by_league.setdefault(c.league_id, []).append(c)
        # The items with no league of their own: for everyone, or for all soccer teams.
        wide_by_sport = {}
        for c in Document.objects.filter(tournament=self.tournament, league__isnull=True).exclude(
            kind=Document.Kind.DOCUMENT
        ):
            wide_by_sport.setdefault(c.sport, []).append(c)
        every = [
            c for configs in [*configs_by_league.values(), *wide_by_sport.values()] for c in configs
        ]
        handed_in = dict(
            Submission.objects.filter(document__in=every, submitted_at__isnull=False)
            .values_list("document")
            .annotate(n=Count("pk"))
        )
        late = dict(
            Submission.objects.filter(document__in=every, late=True)
            .values_list("document")
            .annotate(n=Count("pk"))
        )
        kept_on_time = dict(
            Submission.objects.filter(document__in=every, late=True)
            .filter(versions__late=False)
            .values_list("document")
            .annotate(n=Count("pk", distinct=True))
        )
        teams = dict(
            League.objects.filter(pk__in=[lg.pk for lg in leagues])
            .annotate(n=Count("teams"))
            .values_list("pk", "n")
        )
        reviewers = dict(
            Reviewer.objects.filter(league__in=leagues)
            .values_list("league")
            .annotate(n=Count("pk"))
        )
        shared = {}
        for c in every:
            if c.shared_key:
                shared.setdefault(c.shared_key, []).append(c.league_id)
        abbrevs = {lg.pk: lg.abbrev for lg in leagues}
        blank_rubric = {
            pk
            for pk in Document.objects.filter(
                pk__in=[c.pk for c in every], review_blocks__isnull=True
            ).values_list("pk", flat=True)
        }

        def cell_of(config, league):
            scored_no_rubric = (
                _is_on(config)
                and config.counts_toward_ranking
                and not config.is_unscored
                and config.pk in blank_rubric
            )
            return {
                "config": config,
                "handed_in": handed_in.get(config.pk, 0),
                "late": late.get(config.pk, 0),
                "on_time_kept": kept_on_time.get(config.pk, 0),
                "changed": bool(template_diff(config)),
                "custom": config.template_key not in CATALOGUE,
                "hand_in_text": hand_in_text(config),
                "deadline_date": _deadline_date(config, self.tournament),
                "no_deadline": _is_on(config) and not config.default_deadline,
                "rubric_missing": scored_no_rubric,
                "shared_with": sorted(
                    abbrevs.get(lid, "")
                    for lid in shared.get(config.shared_key, [])
                    if league is None or lid != league.pk
                )
                if config.shared_key
                else [],
            }

        rows = []
        for key, sport, title, sub in WIDE_GROUPS:
            configs = wide_by_sport.get(sport, [])
            cells = [cell_of(c, None) for c in configs]
            on = [c for c in configs if _is_on(c)]
            no_deadline = sum(1 for cell in cells if cell["no_deadline"])
            rows.append(
                {
                    "wide": key,
                    "league": SimpleNamespace(pk=key, abbrev=title, name=sub),
                    "cells": cells,
                    "templates": wide_templates_not_yet_in(self.tournament)
                    if key == "everyone"
                    else [],
                    "team_count": None,
                    "mail": None,
                    "prompts": (
                        [f"{no_deadline} of {len(on)} items have no deadline"]
                        if no_deadline
                        else []
                    ),
                    "done": bool(on) and not no_deadline,
                    "item_count": len(on),
                    "reviewer_count": 0,
                    "deadlines": [],
                    "standard_items": [],
                }
            )
        for league in leagues:
            configs = configs_by_league.get(league.pk, [])
            cells = [cell_of(c, league) for c in configs]
            on = [c for c in configs if _is_on(c)]
            mail = handin_mail_status(league) if on else None
            no_deadline = sum(1 for cell in cells if cell["no_deadline"])
            no_rubric = [cell["config"].name for cell in cells if cell["rubric_missing"]]
            prompts = []
            if not configs:
                prompts.append("No hand-in items yet")
            else:
                if no_deadline:
                    prompts.append(f"{no_deadline} of {len(on)} items have no deadline")
                if no_rubric:
                    prompts.append(
                        f"{', '.join(no_rubric)} has no rubric"
                        if len(no_rubric) == 1
                        else f"{len(no_rubric)} items have no rubric"
                    )
                if not reviewers.get(league.pk):
                    prompts.append("No reviewers")
                if mail is not None and not mail["sent"]:
                    prompts.append("Links not sent")
            rows.append(
                {
                    "league": league,
                    "cells": cells,
                    "templates": templates_not_yet_in(league),
                    "team_count": teams.get(league.pk, 0),
                    "mail": mail,
                    "prompts": prompts,
                    "done": bool(on) and not prompts,
                    "item_count": len(on),
                    "reviewer_count": reviewers.get(league.pk, 0),
                    "deadlines": sorted(
                        {
                            cell["config"].default_deadline
                            for cell in cells
                            if cell["config"].default_deadline
                        }
                    ),
                    "standard_items": standard_items_text(),
                }
            )
        shortcuts = deadline_shortcuts(self.tournament)
        ctx.update(
            {
                "rows": rows,
                "todo": materials_todo(self.tournament),
                "shortcuts": shortcuts,
                "zones": zone_choices(self.tournament),
                "zone_default": AOE_VALUE,
                "tournament_zone": tournament_tz(self.tournament).key,
                "requirements": Document.Requirement.choices,
                "has_leagues": bool(leagues),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "add_item":
            return self._add_item(request)
        if action == "set_requirement":
            return self._set_requirement(request)
        if action == "set_deadline":
            return self._set_deadline(request)
        if action == "bulk_deadline":
            return self._bulk_deadline(request)
        return redirect("materials:hub", slug=self.tournament.slug)

    def _item(self, pk):
        return (
            Document.objects.filter(
                Q(league__league_type=League.Type.SOCCER)
                | Q(league__isnull=True, sport__in=["", League.Type.SOCCER]),
                pk=pk if str(pk).isdigit() else 0,
                tournament=self.tournament,
            )
            .exclude(kind=Document.Kind.DOCUMENT)
            .select_related("league")
            .first()
        )

    @locks_tournament
    def _set_requirement(self, request):
        config = self._item(request.POST.get("item"))
        value = request.POST.get("requirement")
        if config is None or value not in dict(Document.Requirement.choices):
            raise Http404
        config.requirement = value
        config.enabled = value != Document.Requirement.OFF
        config.save(update_fields=["requirement", "enabled"])
        return redirect("materials:hub", slug=self.tournament.slug)

    @locks_tournament
    def _set_deadline(self, request):
        """The inline date of one row: the time and zone it already has (23:59 AoE for a row
        without a deadline); a blank date clears it."""
        config = self._item(request.POST.get("item"))
        if config is None:
            raise Http404
        back = redirect("materials:hub", slug=self.tournament.slug)
        date_text = (request.POST.get("date") or "").strip()
        if not date_text:
            config.default_deadline = None
        else:
            if config.default_deadline:
                from django.utils import timezone

                zone = config.deadline_zone
                local = timezone.localtime(config.default_deadline, zone_tz(zone, self.tournament))
                time_text = f"{local:%H:%M}"
            else:
                zone, time_text = AOE_VALUE, "23:59"
            deadline = _local_deadline(
                date_text, time_text, _zone_value(zone, self.tournament), self.tournament
            )
            if deadline is None:
                messages.error(
                    request, "That date could not be read; the deadline was not changed."
                )
                return back
            config.default_deadline = deadline
            config.deadline_zone = zone
        config.save(update_fields=["default_deadline", "deadline_zone"])
        return back

    def _bulk_deadline(self, request):
        """The bar's button: one deadline on the ticked rows. Rows that already have another
        deadline are listed on a red confirmation first; its tick "Keep rows that already have
        a deadline" leaves them alone."""
        post = request.POST
        back = redirect("materials:hub", slug=self.tournament.slug)
        ids = [i for i in post.getlist("items") if i.isdigit()]
        configs = [c for c in map(self._item, ids) if c is not None]
        zone = post.get("zone") or AOE_VALUE
        if zone not in {value for value, _ in zone_choices(self.tournament)}:
            messages.error(request, "Pick a time zone from the list.")
            return back
        deadline = _local_deadline(
            post.get("date", ""), post.get("time", ""), zone, self.tournament
        )
        if deadline is None:
            messages.error(request, "Pick a date for the deadline first.")
            return back
        if not configs:
            messages.error(request, "Tick the rows the deadline is for first.")
            return back
        replaced = [c for c in configs if c.default_deadline and c.default_deadline != deadline]
        if replaced and not post.get("confirmed"):
            return render(
                request,
                "materials/deadline_confirm.html",
                {
                    "tournament": self.tournament,
                    "tabs": materials_tabs(self.tournament, "items"),
                    "replaced": [
                        {
                            "config": c,
                            "old": deadline_text(
                                c.default_deadline, c.deadline_zone, self.tournament
                            ),
                            "new": deadline_text(
                                deadline, _stored_zone(zone, self.tournament), self.tournament
                            ),
                        }
                        for c in replaced
                    ],
                    "total": len(configs),
                    "ids": [c.pk for c in configs],
                    "date": post.get("date"),
                    "time": post.get("time"),
                    "zone": zone,
                },
            )
        return self._apply_deadline(
            request, configs, deadline, zone, keep=bool(post.get("keep_existing"))
        )

    @locks_tournament
    def _apply_deadline(self, request, configs, deadline, zone, keep):
        changed = 0
        for config in configs:
            if keep and config.default_deadline:
                continue
            config.default_deadline = deadline
            config.deadline_zone = _stored_zone(zone, self.tournament)
            config.save(update_fields=["default_deadline", "deadline_zone"])
            changed += 1
        messages.success(
            request, f"Set the deadline on {changed} item{'s' if changed != 1 else ''}."
        )
        return redirect("materials:hub", slug=self.tournament.slug)

    @locks_tournament
    def _add_item(self, request):
        """ "Add item": from a template that is not a row yet, or a blank item with a name."""
        wide = request.POST.get("league")
        if wide in WIDE_SPORTS:
            return self._add_wide_item(request, wide)
        league = next(
            (lg for lg in self._leagues() if str(lg.pk) == request.POST.get("league")), None
        )
        if league is None:
            raise Http404
        template = request.POST.get("template") or ""
        name = (request.POST.get("name") or "").strip()
        back = redirect("materials:hub", slug=self.tournament.slug)
        if template:
            if template not in {t["key"] for t in templates_not_yet_in(league)}:
                messages.error(request, "That template is already an item of this league.")
                return back
            config, _ = seed_item(league, template)
            if name and name != config.name and not _name_taken(league, name):
                config.name = name
                config.save(update_fields=["name"])
        else:
            if not name:
                messages.error(request, "Give the new item a name.")
                return back
            if _name_taken(league, name):
                messages.error(request, f"{league.abbrev} already has an item called {name}.")
                return back
            config = create_blank_item(league, name)
        messages.success(request, f"Added {config.name} to {league.abbrev}.")
        return redirect(
            "materials:config", slug=self.tournament.slug, abbrev=league.abbrev, pk=config.pk
        )

    def _add_wide_item(self, request, key):
        """ "Add item" of the Everyone / All soccer teams group: an empty, unscored item."""
        sport = WIDE_SPORTS[key]
        name = (request.POST.get("name") or "").strip()
        template = request.POST.get("template") or ""
        back = redirect("materials:hub", slug=self.tournament.slug)
        if template:
            if key != "everyone" or template not in {
                t["key"] for t in wide_templates_not_yet_in(self.tournament)
            }:
                messages.error(request, "That template is already an item for everyone.")
                return back
            chosen = name or CATALOGUE[template].label
            if _name_taken(None, chosen, tournament=self.tournament):
                messages.error(request, f"There is already an item for everyone called {chosen}.")
                return back
            config, _ = seed_wide_item(self.tournament, template, name or None)
            messages.success(request, f"Added {config.name}.")
            return redirect("materials:config_wide", slug=self.tournament.slug, pk=config.pk)
        if not name:
            messages.error(request, "Give the new item a name.")
            return back
        if _name_taken(None, name, tournament=self.tournament):
            messages.error(request, f"There is already an item for everyone called {name}.")
            return back
        config = create_wide_item(self.tournament, name, sport)
        messages.success(request, f"Added {config.name}.")
        return redirect("materials:config_wide", slug=self.tournament.slug, pk=config.pk)


class MaterialsMailTextsView(MaterialsTabMixin, TemplateView):
    """The Mail texts tab: the two saved texts with a preview as the sample team gets them."""

    template_name = "materials/mail_texts.html"
    active_tab = "mail_texts"

    def get_context_data(self, **kwargs):
        from core.mail_texts import ensure_mail_texts, render_preview

        ctx = super().get_context_data(**kwargs)
        texts = ensure_mail_texts(self.tournament) if not self.tournament.is_archived else {}
        ctx["mail_texts"] = [
            {
                "purpose": purpose,
                "text": text,
                "preview": render_preview(self.tournament, text.subject, text.html_body),
            }
            for purpose, text in texts.items()
        ]
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from core.mail_texts import ensure_mail_texts

        text = ensure_mail_texts(self.tournament).get(request.POST.get("purpose"))
        back = redirect("materials:mail_texts", slug=self.tournament.slug)
        if text is None:
            messages.error(request, "Pick one of the mail texts to save.")
            return back
        subject = (request.POST.get("subject") or "").strip()
        if not subject:
            messages.error(request, "The subject cannot be empty; nothing was saved.")
            return back
        text.subject = subject
        text.html_body = sanitize_host_html(request.POST.get("html_body") or "")
        text.save(update_fields=["subject", "html_body"])
        messages.success(request, f"Saved the {text.name.lower()} text.")
        return back


class MaterialsReviewersView(MaterialsTabMixin, TemplateView):
    """The Reviewers tab: who reviews each league, the reviewer conflict rules, and where the
    role is granted."""

    template_name = "materials/reviewers.html"
    active_tab = "reviewers"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(
            self.tournament.leagues.filter(league_type=League.Type.SOCCER).order_by("order", "name")
        )
        by_league = {}
        for row in Reviewer.objects.filter(league__in=leagues).select_related("user"):
            by_league.setdefault(row.league_id, []).append(row.user)
        ctx.update(
            {
                "leagues": [
                    {"league": league, "reviewers": by_league.get(league.pk, [])}
                    for league in leagues
                ],
                "conflict_rules": [
                    (key, text, key not in (self.tournament.materials_conflicts_off or []))
                    for key, text in RULES.items()
                ],
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        on = set(request.POST.getlist("rules")) & set(RULES)
        self.tournament.materials_conflicts_off = [rule for rule in RULES if rule not in on]
        self.tournament.save(update_fields=["materials_conflicts_off"])
        messages.success(request, "Reviewer conflict rules saved.")
        return redirect("materials:reviewers", slug=self.tournament.slug)


def _question_shape(blocks):
    """What the host can have changed in the team-facing questions: titles, ids, types and
    the required flag. The visual builder adds keys the catalogue questions lack (block
    weight, description, max length), so a plain ``==`` never matched after a visual save
    and a hand-in mode change kept the old mode's questions (V4-2)."""
    return [
        (
            block.get("block_id"),
            block.get("title") or "",
            [
                (q.get("question_id"), q.get("type"), q.get("title") or "", bool(q.get("required")))
                for q in block.get("questions") or []
            ],
        )
        for block in blocks or []
    ]


#: Pre-filled in the file-formats box when a material has none, so a file hand-in saves
#: without the host having to know the names.
DEFAULT_FILE_FORMATS = ("pdf", "png", "jpg", "webp", "mp4", "zip")


class MaterialConfigForm(RescueDocumentConfigForm):
    """One material's settings; the rubric points are the tournament's own copy of the
    published numbers."""

    deadline_zone = forms.ChoiceField(
        label="Deadline zone",
        required=False,
        choices=[(AOE_VALUE, "Anywhere on Earth (UTC-12)")],
        initial="aoe",
        help_text=(
            "The deadline is read in this zone. Anywhere on Earth is the last place where the "
            "day ends: 23:59 there is met by every team while it is still that day somewhere."
        ),
    )
    description = forms.CharField(
        required=False,
        label="Description",
        widget=forms.Textarea(attrs={"rows": 6, "data-rich-text": "1", "data-cabinet-picker": "1"}),
        help_text="What teams read above the upload box. Attach a file from the Cabinet.",
    )
    name = forms.CharField(
        max_length=120,
        required=False,
        label="Name",
        help_text="What teams and organizers see for this item. Unique within the league.",
    )
    scope = forms.ChoiceField(
        required=False,
        label="Who hands this in",
        choices=[],
    )
    formats = forms.CharField(
        required=False,
        label="File formats",
        help_text="Comma-separated, for file hand-in. Pre-filled with the usual ones; remove any you do not want.",
    )
    scoring_max_points = forms.DecimalField(
        label="Maximum points",
        min_value=0,
        decimal_places=2,
        required=False,
        help_text="The most this material can give. The ranking weight is this number.",
    )
    unscored = forms.BooleanField(
        required=False,
        label="Unscored submission",
        help_text=(
            "Collected and reviewed, but gives no number and is left out of the ranking and "
            "its total. The page only shows whether it was reviewed."
        ),
    )
    scoring_bonus_points = forms.DecimalField(
        label="Of which bonus points", min_value=0, decimal_places=2, required=False
    )

    class Meta:
        model = Document
        fields = [
            "requirement",
            "hand_in",
            "max_file_mb",
            "default_deadline",
            "late_policy",
            "late_penalty_percent",
            "counts_toward_ranking",
            "max_length",
        ]

    ORDER = (
        "name",
        "scope",
        "description",
        "requirement",
        "hand_in",
        "formats",
        "max_file_mb",
        "deadline_zone",
        "default_deadline",
        "late_policy",
        "late_penalty_percent",
        "unscored",
        "counts_toward_ranking",
        "scoring_max_points",
        "scoring_bonus_points",
        "max_length",
    )

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, tournament=tournament, **kwargs)
        self._tournament = tournament
        instance = self.instance
        self.fields["name"].initial = instance.name
        from core.models import tournament_tz

        self.fields["deadline_zone"].choices = zone_choices(tournament)
        # An item with no deadline yet starts on AoE; one saved in the tournament zone (blank)
        # keeps it; any other keeps the zone it was set in.
        stored = instance.deadline_zone or tournament_tz(tournament).key
        zone = (self.data.get("deadline_zone") if self.is_bound else None) or (
            stored if instance.default_deadline else AOE_VALUE
        )
        self.fields["deadline_zone"].initial = zone
        if zone != tournament_tz(tournament).key:
            # Read and show the deadline field in the chosen zone instead of the tournament's.
            tz = zone_tz(zone, tournament)
            self.fields["default_deadline"].tz = tz
            label = "Anywhere on Earth (UTC-12)" if zone == AOE_VALUE else zone
            self.fields["default_deadline"].help_text = f"Time zone: {label}."
        self.fields["description"].initial = instance.description
        self.fields["formats"].initial = ", ".join(instance.file_formats or DEFAULT_FILE_FORMATS)
        scoring = instance.scoring or {}
        maximum = scoring.get("max_points")
        self.fields["scoring_max_points"].initial = (
            maximum if maximum is not None else instance.ranking_points
        )
        self.fields["unscored"].initial = instance.is_unscored
        self.fields["counts_toward_ranking"].help_text = "Ignored while the submission is unscored."
        self.fields["scoring_bonus_points"].initial = scoring.get("bonus_points")
        self._init_scope()

    # -- Who hands this in (P-M3) ---------------------------------------------------------
    def _can_widen(self) -> bool:
        """Only an unscored item with no rubric can be handed in by more than one league: a
        scored or reviewed item has its own rubric, reviewers and award ranking per league."""
        instance = self.instance
        return bool(instance.pk and instance.is_unscored and not instance.review_blocks.exists())

    def _scope_value(self) -> str:
        instance = self.instance
        if instance.league_id:
            return f"league:{instance.league_id}"
        return "soccer" if instance.sport else "everyone"

    def _init_scope(self):
        instance = self.instance
        field = self.fields["scope"]
        self._soccer_leagues = list(
            League.objects.filter(
                tournament=self._tournament, league_type=League.Type.SOCCER
            ).order_by("order", "name")
        )
        if self._can_widen():
            choices = [("everyone", "Everyone (all teams of the tournament)")]
            choices.append(("soccer", "All soccer teams"))
            choices += [
                (f"league:{lg.pk}", f"One league: {lg.abbrev} {lg.name}")
                for lg in self._soccer_leagues
            ]
            field.help_text = ""
        elif instance.league_id:
            choices = [(self._scope_value(), f"This league only ({instance.league.abbrev})")]
            if instance.template_key in STANDARD:
                choices.append(("together", "These leagues (created together)"))
            field.help_text = (
                "Scored or reviewed items belong to one league, or to several leagues that "
                "were created together: each league has its own rubric, reviewers and award "
                "ranking. An unscored item with no rubric can be handed in by everyone or by "
                "all soccer teams."
            )
        else:
            choices = [(self._scope_value(), instance.scope_label)]
        field.choices = choices
        shared = bool(instance.shared_key)
        field.initial = (
            "together"
            if shared and instance.league_id and not self._can_widen()
            else (self._scope_value())
        )

    def clean_scope(self):
        value = self.cleaned_data.get("scope") or self.fields["scope"].initial
        if value in ("everyone", "soccer") and self.data.get("unscored") in (None, "", "off"):
            raise forms.ValidationError(
                "Only an unscored item can be handed in by everyone or by all soccer teams."
            )
        return value

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split()) or self.instance.name
        if not name:
            raise forms.ValidationError("Give the item a name.")
        if _name_taken(
            self.instance.league,
            name,
            exclude_pk=self.instance.pk,
            tournament=self._tournament,
        ):
            raise forms.ValidationError(
                f"This league already has an item called {name}."
                if self.instance.league_id
                else f"There is already an item for everyone called {name}."
            )
        return name

    def clean_description(self):
        return sanitize_host_html(self.cleaned_data.get("description") or "")

    def clean_formats(self):
        formats = [f.strip().lower().lstrip(".") for f in self.cleaned_data["formats"].split(",")]
        formats = [f for f in formats if f]
        known = set(forms_formats())
        unknown = [f for f in formats if f not in known]
        if unknown:
            raise forms.ValidationError(f"Unknown format(s): {', '.join(unknown)}.")
        return formats

    def clean(self):
        cleaned = super().clean()
        # An empty list used to fall back to pdf-only at upload time without saying so (V4-24).
        if (
            cleaned.get("hand_in") == Document.HandIn.FILE
            and "formats" in cleaned
            and not cleaned["formats"]
        ):
            self.add_error("formats", "Name at least one file format for a file hand-in.")
        target = cleaned.get("scope")
        name = cleaned.get("name")
        if target and name and target != self._scope_value() and target != "together":
            league = self._target_league(target)
            if _name_taken(league, name, exclude_pk=self.instance.pk, tournament=self._tournament):
                self.add_error(
                    "scope",
                    f"{name} is already an item of {league.abbrev}."
                    if league
                    else f"There is already an item for everyone called {name}.",
                )
        maximum, bonus = cleaned.get("scoring_max_points"), cleaned.get("scoring_bonus_points")
        if maximum is not None and bonus is not None and bonus > maximum:
            self.add_error(
                "scoring_bonus_points",
                f"The bonus points ({bonus:f}) are part of the maximum ({maximum:f}) and can't "
                "be higher than it.",
            )
        return cleaned

    def clean_late_penalty_percent(self):
        return self.cleaned_data["late_penalty_percent"] or 0

    def _target_league(self, scope):
        """The league a ``league:<pk>`` scope names, else ``None`` (a league-less scope)."""
        if scope.startswith("league:"):
            return next((lg for lg in self._soccer_leagues if f"league:{lg.pk}" == scope), None)
        return None

    def _apply_scope(self, saved, scope):
        """Move ``saved`` to ``scope`` (not saved yet). Wider scopes drop the "created together"
        link: the item is then one row of its own."""
        offered = {value for value, _label in self.fields["scope"].choices}
        if scope == "everyone":
            saved.league, saved.sport, saved.shared_key = None, "", None
        elif scope == "soccer":
            saved.league, saved.sport, saved.shared_key = None, League.Type.SOCCER, None
        elif scope.startswith("league:"):
            league = self._target_league(scope)
            if league is not None and league.pk != saved.league_id:
                saved.league, saved.sport, saved.shared_key = league, "", None
            elif "together" in offered and saved.shared_key:
                saved.shared_key = None  # "This league only" on a row that was linked

    def save(self, commit=True):
        instance = self.instance
        previous_hand_in = (
            Document.objects.filter(pk=instance.pk).values_list("hand_in", flat=True).first()
        )
        unchanged_blocks = _question_shape(self.cleaned_data["blocks_json"]) == _question_shape(
            instance.blocks
        )
        instance.name = self.cleaned_data["name"]
        instance.description = self.cleaned_data["description"]
        zone = self.cleaned_data.get("deadline_zone")
        if zone:
            from core.models import tournament_tz

            instance.deadline_zone = "" if zone == tournament_tz(self._tournament).key else zone
        instance.file_formats = self.cleaned_data["formats"]
        instance.enabled = self.cleaned_data["requirement"] != Document.Requirement.OFF
        scoring = dict(instance.scoring or {})
        for field, key in (
            ("scoring_max_points", "max_points"),
            ("scoring_bonus_points", "bonus_points"),
        ):
            value = self.cleaned_data.get(field)
            if value is not None:
                scoring[key] = float(value)
        scoring["unscored"] = bool(self.cleaned_data.get("unscored"))
        instance.scoring = scoring
        # The maximum is the source; the ranking weight follows it (V4-6).
        if scoring.get("max_points") is not None:
            instance.ranking_points = Decimal(str(scoring["max_points"]))
        saved = super().save(commit=False)
        scope = self.cleaned_data.get("scope")
        if scope and scope != "together":
            self._apply_scope(saved, scope)
        if scoring["unscored"]:
            saved.counts_toward_ranking = False
        # A changed hand-in mode with the questions left alone swaps in that mode's questions.
        if previous_hand_in and previous_hand_in != instance.hand_in and unchanged_blocks:
            instance.blocks = blocks_for(instance.template_key, instance.hand_in, instance.name)
        if commit:
            saved.save()
            sync_linked_files(saved)
            if scope == "together":
                link_shared(saved)
        return saved


def scope_files(config):
    """The Cabinet files an item can attach: its league's folder, the Everyone folder and its
    sport's folder (the item's scope, P-M5)."""
    from django.db.models import Q

    from documents.models import CabinetFile

    sport = config.league.league_type if config.league_id else config.sport
    scope = Q(league=None, team=None, sport="")
    if config.league_id:
        scope |= Q(league_id=config.league_id)
    if sport:
        scope |= Q(league=None, team=None, sport=sport)
    return CabinetFile.objects.filter(tournament_id=config.tournament_id).filter(scope)


def sync_linked_files(config):
    """Rebuild ``config.linked_files`` from the Cabinet links in its description. Only files of
    the item's scope count; anything else in the text stays a dead link."""
    wanted = {int(pk) for pk in CABINET_LINK_RE.findall(config.description or "")}
    config.linked_files.set(scope_files(config).filter(pk__in=wanted))


def forms_formats():
    from documents.forms import RescueDocumentFileUploadForm

    return list(RescueDocumentFileUploadForm._FORMAT_RULES)


class ItemScopeMixin:
    """Lets an item view serve the league URL (``leagues/<abbrev>/materials/<pk>/...``) and the
    league-less one (``materials/items/<pk>/...``) of an item for everyone or for all soccer
    teams (P-M3). ``self.league`` is ``None`` on the second; list this mixin before the league
    mixins."""

    capability_sport = Sport.SOCCER

    @cached_property
    def league(self):
        if "abbrev" not in self.kwargs:
            return None
        return super().league

    def url_kwargs(self) -> dict:
        if self.league is None:
            return TournamentScopedMixin.url_kwargs(self)
        return super().url_kwargs()

    def scope_context(self) -> dict:
        if self.league is None:
            return TournamentScopedMixin.scope_context(self)
        return super().scope_context()

    def item_or_404(self):
        """The hand-in item of the URL: a row of the URL's league, or a league-less row of
        this tournament that reaches soccer teams."""
        if self.league is None:
            config = Document.objects.filter(
                tournament=self.tournament,
                league__isnull=True,
                sport__in=["", League.Type.SOCCER],
                pk=self.kwargs["pk"],
                kind=Document.Kind.ITEM,
            ).first()
        else:
            config = Document.objects.filter(
                league=_require_soccer_league(self.league),
                pk=self.kwargs["pk"],
                kind=Document.Kind.ITEM,
            ).first()
        if config is None:
            raise Http404
        return config

    def item_url(self, name, config=None, **extra):
        """URL of the view ``name`` (``config``, ``delete``, ``item_files``) for the item in its
        scope as it is now."""
        config = config or self.item_or_404()
        if config.league_id:
            return reverse(
                f"materials:{name}",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": config.league.abbrev,
                    "pk": config.pk,
                    **extra,
                },
            )
        return reverse(
            f"materials:{name}_wide",
            kwargs={"slug": self.tournament.slug, "pk": config.pk, **extra},
        )


class MaterialConfigView(ItemScopeMixin, RescueDocumentConfigView):
    """One hand-in item of one soccer league: settings, team-facing questions and rubric
    points. Reuses the Rescue builder page."""

    template_name = "rescue/document_config.html"
    form_class = MaterialConfigForm

    def _config(self):
        config = self.item_or_404()
        return config.league, config

    def _get_or_create_config(self):
        return self._config()

    def _existing_config(self):
        return self._config()

    def get(self, request, *args, **kwargs):
        league, config = self._config()
        form = self._form_class()(instance=config, tournament=self.tournament)
        return render(request, self.template_name, self._context(league, config, form))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "load_template":
            league, config = self._config()
            template_key = config.template_key if config.template_key in STANDARD else None
            if template_key is None:
                raise Http404
            with transaction.atomic():
                dropped = ReviewAssignment.objects.filter(review_block__document=config).count()
                sync_review_blocks(
                    league, rubric_payload(load_template(template_key)), config=config
                )
                kept = ReviewAssignment.objects.filter(review_block__document=config).count()
            messages.success(
                request,
                "The published rubric was loaded. Your scoring settings stay."
                + (
                    f" {dropped - kept} reviewer assignment(s) of blocks that are gone were removed."
                    if dropped > kept
                    else ""
                ),
            )
            return self._redirect(league, stay=True)
        return super().post(request, *args, **kwargs)

    def _redirect(self, league, *, stay=False):
        # In the wizard's hand-in step a saved material goes back to the team materials list,
        # where the other materials are set up (N81). Loading the template stays on the page.
        if not stay and wizard.on_step(self.request, self.tournament, "handin"):
            return redirect("materials:hub", slug=self.tournament.slug)
        # The scope may just have changed, so the URL follows the row as it is saved now.
        config = Document.objects.filter(pk=self.kwargs["pk"]).first() or self.item_or_404()
        return redirect(self.item_url("config", config))

    def _context(self, league, config, form):
        ctx = super()._context(league, config, form)
        pk = config.pk
        ctx.update(
            {
                "material": True,
                "material_label": config.name,
                "has_template_rubric": config.template_key in STANDARD,
                "picker_url": self.item_url("item_files", config),
                "delete_url": self.item_url("delete", config),
                "hub_url": reverse("materials:hub", kwargs={"slug": self.tournament.slug}),
                "teams_url": None,
                "not_set_up": False,
                "scope_label": config.scope_label,
                "import_teams_url": reverse(
                    "materials:import_teams", kwargs={"slug": self.tournament.slug}
                ),
                "results_url": (
                    reverse("materials:results", kwargs={"slug": self.tournament.slug, "pk": pk})
                    if self.staff.everything and choice_questions(config)
                    else None
                ),
                # Review pages belong to a league's rubric; an item for several leagues has none.
                "review_links": [
                    (label, review_path(page, self.tournament, league, item=pk))
                    for label, page in (
                        ("Rubric", "config"),
                        ("Reviewers", "assignments"),
                        ("Status", "status"),
                        ("Review queue", "queue"),
                    )
                ]
                if league is not None
                else [],
                "material_fields": [form[name] for name in MaterialConfigForm.ORDER],
            }
        )
        return ctx


def choice_questions(config) -> list[dict]:
    """The ``choice`` questions of ``config``'s form, in order. Blocks the builder cannot read
    (a ``null`` entry an older save left) are skipped."""
    return [
        q
        for block in config.blocks or []
        if isinstance(block, dict) and isinstance(block.get("questions"), list)
        for q in block["questions"]
        if isinstance(q, dict) and q.get("type") == "choice"
    ]


class ImportTeamsView(CapabilityRequiredMixin, TournamentScopedMixin, View):
    """GET: the tournament's teams as JSON for the "Import teams..." dialog of a choice question
    (P-M12): every team with its league, regions and organizations. The dialog filters them in
    the page."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.SOCCER
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        from core.models import Team

        leagues = list(self.tournament.leagues.order_by("order", "name"))
        teams = Team.objects.filter(league__tournament=self.tournament).select_related("league")
        return JsonResponse(
            {
                "leagues": [
                    {
                        "abbrev": lg.abbrev,
                        "name": lg.name,
                        "soccer": lg.league_type == League.Type.SOCCER,
                    }
                    for lg in leagues
                ],
                "teams": [
                    {
                        "id": t.pk,
                        "name": t.name,
                        "league": t.league.abbrev,
                        "regions": list(t.regions or []),
                        "organizations": list(t.organizations or []),
                    }
                    for t in sorted(teams, key=lambda t: (t.league.order, t.league.name, t.name))
                ],
            }
        )


class MaterialResultsView(CapabilityRequiredMixin, TournamentScopedMixin, TemplateView):
    """The Results tab of an item with a choice question (P-M12), for hosts only: the votes per
    option, and under them each team's vote with its other answers (the "Why?")."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "materials/vote_results.html"

    def _config(self):
        config = (
            Document.objects.filter(
                Q(league__league_type=League.Type.SOCCER)
                | Q(league__isnull=True, sport__in=["", League.Type.SOCCER]),
                tournament=self.tournament,
                pk=self.kwargs["pk"],
                kind=Document.Kind.ITEM,
            )
            .select_related("league")
            .first()
        )
        if config is None or not choice_questions(config):
            raise Http404
        return config

    def get_context_data(self, **kwargs):
        from documents.submit import choice_keys, choice_labels

        ctx = super().get_context_data(**kwargs)
        config = self._config()
        reached = {
            row.team.pk for row in submission_rows(self.tournament) if row.config.pk == config.pk
        }
        documents = list(
            Submission.objects.filter(document=config, submitted_at__isnull=False)
            .select_related("portal__team__league")
            .order_by("portal__team__name")
        )
        questions = [
            q
            for block in config.blocks or []
            for q in block.get("questions") or []
            if q.get("type") not in ("explanationOnly",)
        ]
        tables = []
        for question in choice_questions(config):
            tally = {}
            for document in documents:
                for key in choice_keys(document.answers.get(question["question_id"])):
                    tally[key] = tally.get(key, 0) + 1
            labels = {o["key"]: o["label"] for o in question.get("options") or []}
            order = {o["key"]: i for i, o in enumerate(question.get("options") or [])}
            rows = sorted(
                (
                    {
                        "key": key,
                        "label": labels.get(key, "(an option that was removed)"),
                        "votes": n,
                    }
                    for key, n in tally.items()
                ),
                key=lambda r: (-r["votes"], order.get(r["key"], len(order)), r["label"]),
            )
            top = max((r["votes"] for r in rows), default=0)
            for row in rows:
                row["percent"] = round(100 * row["votes"] / top) if top else 0
            tables.append({"question": question, "rows": rows})
        votes = []
        for document in documents:
            answers = []
            for question in questions:
                value = document.answers.get(question["question_id"])
                if question["type"] == "choice":
                    value = ", ".join(choice_labels(question, value))
                elif question["type"] in DOCUMENT_FILE_QUESTION_TYPES:
                    continue
                if value in (None, "", []):
                    continue
                answers.append(
                    {
                        "title": question["title"],
                        "value": value,
                        "html": question["type"] == "input",
                    }
                )
            votes.append({"team": document.portal.team, "answers": answers})
        ctx.update(
            {
                "tournament": self.tournament,
                "config": config,
                "tables": tables,
                "votes": votes,
                "voted": len(documents),
                "reached": len(reached),
                "back_url": (
                    reverse(
                        "materials:config",
                        kwargs={
                            "slug": self.tournament.slug,
                            "abbrev": config.league.abbrev,
                            "pk": config.pk,
                        },
                    )
                    if config.league_id
                    else reverse(
                        "materials:config_wide",
                        kwargs={"slug": self.tournament.slug, "pk": config.pk},
                    )
                ),
            }
        )
        return ctx


class MaterialItemFilesView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    """The Cabinet picker behind the description editor's "Attach file": GET lists the item's
    scope (this league's folder, Everyone, the sport's folder) as JSON; POST uploads a file into
    one of those folders and returns it, so a host never has to leave the item page."""

    required_caps = Cap.DOCS_CONFIGURE

    def _config(self):
        return self.item_or_404()

    def _folders(self, config):
        league = config.league
        caps = self.staff.caps(league, self.capability_sport)
        can = Cap.TEAM_RESOURCES in caps
        folders = []
        if league is not None:
            folders.append(("league", f"{league.abbrev} folder", can))
        sport = league.league_type if league is not None else config.sport
        if sport:
            folders.append(("sport", f"All {League.Type(sport).label} teams", can))
        folders.append(("everyone", "Everyone", self.staff.everything))
        return folders

    @staticmethod
    def _in_folder(file, key):
        return {"league": bool(file.league_id), "sport": bool(file.sport)}.get(
            key, not file.league_id and not file.sport
        )

    def get(self, request, *args, **kwargs):
        config = self._config()
        files = list(scope_files(config).order_by("original_name"))
        return JsonResponse(
            {
                "folders": [
                    {
                        "key": key,
                        "label": label,
                        "can_upload": can and not self.tournament.is_archived,
                        "files": [
                            {"id": f.pk, "name": f.original_name, "size": f.size}
                            for f in files
                            if self._in_folder(f, key)
                        ],
                    }
                    for key, label, can in self._folders(config)
                ]
            }
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from documents.forms import CabinetFileUploadForm
        from documents.models import CabinetFile

        config = self._config()
        allowed = {key for key, _label, can in self._folders(config) if can}
        folder = request.POST.get("folder")
        if folder not in {key for key, _label, _can in self._folders(config)}:
            return JsonResponse({"error": "Name the folder to upload to."}, status=400)
        if folder not in allowed:
            return JsonResponse({"error": "You cannot upload to that folder."}, status=403)
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({"error": " ".join(form.errors["file"])}, status=400)
        upload = form.cleaned_data["file"]
        row = CabinetFile.objects.create(
            tournament=self.tournament,
            league=config.league if folder == "league" else None,
            sport=(config.league.league_type if config.league_id else config.sport)
            if folder == "sport"
            else "",
            file=upload,
            original_name=upload.name,
            content_type=upload.content_type or "",
            size=upload.size,
            uploaded_by=request.user,
        )
        return JsonResponse({"id": row.pk, "name": row.original_name, "size": row.size})


class MaterialDeleteView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Delete an item from its settings page, after a red confirmation that names what goes
    with it: the teams' hand-ins and their versions, and the rubric and its reviews. "Off"
    keeps the row, so deleting is never the only way to hide an item."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "materials/item_delete.html"

    def _config(self):
        return self.item_or_404()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        documents = Submission.objects.filter(document=config)
        handed_in = documents.filter(submitted_at__isnull=False).count()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "scope_label": config.scope_label,
                "config": config,
                "handed_in": handed_in,
                "versions": SubmissionVersion.objects.filter(submission__document=config).count(),
                "review_blocks": ReviewBlock.objects.filter(document=config).count(),
                "cancel_url": self.item_url("config", config),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        name = config.name
        config.delete()
        messages.success(request, f"Deleted {name} from {config.scope_label}.")
        return redirect("materials:hub", slug=self.tournament.slug)


class UseStandardItemsView(CapabilityRequiredMixin, TournamentScopedMixin, View):
    """POST: the "Use the standard items" button of one league (P-M1')."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.SOCCER
    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        league = self.tournament.leagues.filter(
            league_type=League.Type.SOCCER, pk=request.POST.get("league")
        ).first()
        if league is None:
            messages.error(request, "Pick a soccer league to add the standard items to.")
            return redirect("materials:hub", slug=self.tournament.slug)
        created = use_standard_items(league)
        if created:
            messages.success(
                request,
                f"Added {created} standard item{'s' if created != 1 else ''} to {league.abbrev}.",
            )
        else:
            messages.info(request, f"{league.abbrev} already has every standard item.")
        return redirect("materials:hub", slug=self.tournament.slug)


class MaterialResetView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Reset an item to its template: a red confirmation page naming each field that goes back,
    then the POST (P-M1'). Only template-governed fields change."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "materials/reset_confirm.html"

    def _config(self):
        league = _require_soccer_league(self.league)
        config = Document.objects.filter(
            league=league, pk=self.kwargs["pk"], kind=Document.Kind.ITEM
        ).first()
        if config is None or config.template_key not in STANDARD:
            raise Http404
        return config

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "config": config,
                "fields": [TEMPLATE_FIELDS[k] for k in template_diff(config)],
                "template_label": STANDARD[config.template_key].label,
                "cancel_url": reverse("materials:hub", kwargs={"slug": self.tournament.slug}),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        changed = reset_to_template(config)
        if changed:
            messages.success(
                request,
                f"{config.name} is back to the template: {', '.join(changed).lower()}.",
            )
        else:
            messages.info(request, f"{config.name} already matches its template.")
        return redirect("materials:hub", slug=self.tournament.slug)


class MaterialsMyReviewsView(TournamentScopedMixin, TemplateView):
    """The signed-in reviewer's soccer materials: for each soccer league they hold a reviewer
    row in, the materials that are on, linking to that material's queue. Like Rescue's page,
    a user with nothing to list gets a 404 (hosts included: their entry is the hub)."""

    template_name = "materials/my_reviews.html"

    def dispatch(self, request, *args, **kwargs):
        from documents.models import Reviewer

        self.grants = (
            list(
                Reviewer.objects.filter(
                    user=request.user,
                    league__tournament=self.tournament,
                    league__league_type=League.Type.SOCCER,
                ).select_related("league")
            )
            if request.user.is_authenticated
            else []
        )
        if not self.grants:
            self.ensure_visible(request)
            if not request.user.is_authenticated:
                return redirect_to_login(request.get_full_path())
            raise Http404("You are not a materials reviewer in this tournament.")
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = sorted((g.league for g in self.grants), key=lambda lg: (lg.order, lg.name))
        configs = Document.objects.filter(league__in=leagues, enabled=True).exclude(
            kind=Document.Kind.DOCUMENT
        )
        by_league = {}
        for config in configs.exclude(requirement=Document.Requirement.OFF):
            by_league.setdefault(config.league_id, []).append(config)
        ctx["tournament"] = self.tournament
        ctx["groups"] = [
            {"league": league, "configs": by_league.get(league.pk, [])} for league in leagues
        ]
        return ctx


TODO_GROUPS = (
    ("overdue", "Overdue"),
    ("under_24h", "Due within 24 hours"),
    ("under_7d", "Due within 7 days"),
    ("later", "Later"),
    ("no_deadline", "No deadline"),
)


def materials_todo(tournament, *, now=None) -> list[dict]:
    """Required materials a team has not handed in, grouped by how soon they are due.

    One entry per (team, material) with ``absolutely needed`` semantics: only materials set to
    required count, optional ones never appear. Returns ``[{"key", "label", "items"}]`` for the
    non-empty groups in urgency order; an item is ``{"team", "league", "config", "deadline",
    "closed"}`` (``closed``: past the deadline and the host closed it, so it can no longer be
    handed in). A fixed number of queries; the Materials hub shows it and the to-do list
    (#309, #386) reads the same function.
    """
    from datetime import timedelta

    from django.utils import timezone

    now = now or timezone.now()
    configs = list(
        Document.objects.filter(
            Q(league__league_type=League.Type.SOCCER)
            | Q(league__isnull=True, sport__in=["", League.Type.SOCCER]),
            tournament=tournament,
            enabled=True,
            requirement=Document.Requirement.REQUIRED,
        )
        .exclude(kind=Document.Kind.DOCUMENT)
        .select_related("league")
        .order_by(F("league__order").asc(nulls_first=True), "order", "id")
    )
    if not configs:
        return []
    documents = {
        (d.document_id, d.portal.team_id): d
        for d in Submission.objects.filter(document__in=configs).select_related("portal")
    }
    teams_by_league = {}
    soccer_teams = []
    for team in tournament_teams(tournament):
        teams_by_league.setdefault(team.league_id, []).append(team)
        soccer_teams.append(team)
    buckets = {key: [] for key, _ in TODO_GROUPS}
    for config in configs:
        for team in teams_of_item(config, teams_by_league, soccer_teams):
            document = documents.get((config.pk, team.pk))
            if document is not None and (document.submitted_at or not document.enabled):
                continue
            deadline = (document.deadline if document else None) or config.default_deadline
            if deadline is None:
                key = "no_deadline"
            elif deadline < now:
                key = "overdue"
            elif deadline < now + timedelta(hours=24):
                key = "under_24h"
            elif deadline < now + timedelta(days=7):
                key = "under_7d"
            else:
                key = "later"
            buckets[key].append(
                {
                    "team": team,
                    "league": team.league,
                    "config": config,
                    "deadline": deadline,
                    "closed": key == "overdue" and config.late_policy == Document.LatePolicy.CLOSED,
                }
            )
    for items in buckets.values():
        items.sort(key=lambda i: (i["deadline"] is None, i["deadline"], i["team"].name))
    return [
        {"key": key, "label": label, "items": buckets[key]}
        for key, label in TODO_GROUPS
        if buckets[key]
    ]


def tournament_teams(tournament):
    """The soccer teams of ``tournament``, by name, each with its league loaded."""
    from core.models import Team

    return (
        Team.objects.filter(league__tournament=tournament, league__league_type=League.Type.SOCCER)
        .select_related("league")
        .order_by("name")
    )


def missing_items_by_team(tournament, names=None) -> dict[int, list[str]]:
    """``{team pk: [item names]}`` of the items each soccer team still has to hand in, for items
    that are on. ``names`` narrows it to those item names (blank: every item). A team that
    has handed in everything is a key with an empty list, so the caller can tell "complete"
    from "has no items". Reads the same rows as the hand-in filter page."""
    from documents.submissions import submission_rows

    wanted = set(names or ())
    out: dict[int, list[str]] = {}
    for row in submission_rows(tournament):
        missing = out.setdefault(row.team.pk, [])
        if row.status == "missing" and (not wanted or row.config.name in wanted):
            missing.append(row.config.name)
    return out

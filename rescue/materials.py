"""Soccer materials setup (#402): the per-tournament hub and the per-material config page.

The same document system as Rescue's (``rescue.documents``) with a material kind per config:
the host sets, per league and material, whether it is required, optional or off, how it is
handed in, the deadline and the late rule, the rubric and its points.
"""

from decimal import Decimal

from django import forms
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import transaction
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.generic import TemplateView, View

from core import wizard
from core.archive import lock_tournament, locks_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League
from core.roles import Cap, Sport
from rescue.conflicts import RULES
from rescue.documents import (
    DocumentConfig,
    RescueDocumentConfigView,
    TeamDocument,
    document_config_for,
)
from rescue.forms import RescueDocumentConfigForm
from rescue.review import ReviewAssignment, review_path, sync_review_blocks
from soccer.materials import CATALOGUE, KINDS, blocks_for, load_template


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


@transaction.atomic
def ensure_material(league, kind, tournament=None, deadline=None):
    """``(config, created)``: the league's ``kind`` config with the catalogue defaults and the
    published rubric as a starting point, created when missing. Existing rows are untouched.
    ``deadline`` is the hand-in deadline a newly created config starts with."""
    spec = CATALOGUE[kind]
    template = load_template(kind)
    config, created = DocumentConfig.objects.get_or_create(
        league=league,
        kind=kind,
        defaults={
            "tournament": tournament or league.tournament,
            "enabled": spec.requirement != DocumentConfig.Requirement.OFF,
            "requirement": spec.requirement,
            "hand_in": spec.hand_in,
            "file_formats": list(spec.file_formats),
            "max_file_mb": spec.max_file_mb,
            "default_deadline": deadline,
            "late_policy": DocumentConfig.LatePolicy.ACCEPT_LATE,
            "counts_toward_ranking": spec.counts_toward_ranking,
            "ranking_points": spec.ranking_points,
            "score_mode": DocumentConfig.ScoreMode.ABSOLUTE,
            "scoring": {**template["scoring"], **({"unscored": True} if spec.unscored else {})},
            "order": spec.order,
            "blocks": blocks_for(kind, spec.hand_in),
        },
    )
    if created:
        sync_review_blocks(league, rubric_payload(template), config=config)
    return config, created


def ensure_soccer_materials(league) -> int:
    """Create every missing material of ``league``; returns how many were created."""
    return sum(ensure_material(league, kind)[1] for kind in KINDS)


def materials_offer(league) -> list[dict]:
    """What "Set up the standard materials" would create for a soccer league: one entry per
    catalogue material the league has no config for yet, with the defaults it would start with.

    The seam for a to-do or setup-checklist step (#386, #339): a step is open while this list
    is not empty, and its action is ``set_up_materials``. Nothing here creates anything."""
    if league.league_type != League.Type.SOCCER:
        return []
    existing = set(
        DocumentConfig.objects.filter(league=league)
        .exclude(kind=DocumentConfig.Kind.DOCUMENT)
        .values_list("kind", flat=True)
    )
    requirements = dict(DocumentConfig.Requirement.choices)
    hand_ins = dict(DocumentConfig.HandIn.choices)
    offer = []
    for kind in KINDS:
        if kind in existing:
            continue
        spec = CATALOGUE[kind]
        offer.append(
            {
                "kind": kind,
                "label": spec.label,
                "requirement": requirements.get(spec.requirement, spec.requirement),
                "hand_in": hand_ins.get(spec.hand_in, spec.hand_in),
                "points": spec.ranking_points
                if spec.counts_toward_ranking and not spec.unscored
                else None,
            }
        )
    return offer


def set_up_materials(league, kinds=None, deadline=None) -> int:
    """Create the missing standard materials of a soccer league (all, or only ``kinds``);
    returns how many were created, each starting with ``deadline`` as its hand-in deadline
    (none when ``None``). Only ever called from an explicit request: a league never
    gets its materials by itself. The tournament row is locked first, so an archive that lands
    meanwhile refuses the write (``TournamentArchived``)."""
    with transaction.atomic():
        lock_tournament(league.tournament_id)
        return sum(
            ensure_material(league, kind, deadline=deadline)[1]
            for kind in KINDS
            if kinds is None or kind in set(kinds)
        )


def handin_mail_default(league) -> tuple[str, str]:
    """``(subject, html body)`` of the default mail that sends a league's hand-in links.
    The body asks teams to submit by the earliest deadline of the league's active materials,
    in the tournament's time zone, and leaves that sentence out when none has a deadline."""
    from django.utils import timezone as dj_timezone

    from core.models import tournament_tz

    deadlines = [
        c.default_deadline
        for c in DocumentConfig.objects.filter(league=league, enabled=True)
        .exclude(kind=DocumentConfig.Kind.DOCUMENT)
        .exclude(requirement=DocumentConfig.Requirement.OFF)
        if c.default_deadline
    ]
    body = (
        "<p>Hi ${team_name},</p>"
        "<p>Please hand in your materials for <strong>${tournament_name}</strong> "
        "(${league_name}) through your private link.</p>"
    )
    if deadlines:
        due = dj_timezone.localtime(min(deadlines), tournament_tz(league.tournament))
        body += f"<p>Please submit by {due:%A %-d %B %Y, %H:%M} ({league.tournament.timezone}).</p>"
    body += '<p><a href="${portal_url}">Hand in your materials</a></p>'
    return "Hand in your materials - ${tournament_name}", body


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


def mark_links_sent(league, *, at=None) -> int:
    """Record that the teams of ``league`` were sent their hand-in links: stamps every soccer
    material that is on and still unstamped; returns how many were stamped. The tournament row
    is locked first, so an archive that lands meanwhile refuses the write."""
    from django.utils import timezone

    at = at or timezone.now()
    with transaction.atomic():
        lock_tournament(league.tournament_id)
        configs = list(
            DocumentConfig.objects.filter(league=league, links_sent_at=None, enabled=True)
            .exclude(kind=DocumentConfig.Kind.DOCUMENT)
            .exclude(requirement=DocumentConfig.Requirement.OFF)
        )
        for config in configs:
            # One save per row, so each stamp is audit-logged.
            config.links_sent_at = at
            config.save(update_fields=["links_sent_at"])
        return len(configs)


def _is_on(config) -> bool:
    return config.enabled and config.requirement != DocumentConfig.Requirement.OFF


def _require_soccer_league(league):
    if league.league_type != League.Type.SOCCER:
        raise Http404
    return league


class MaterialsHubView(CapabilityRequiredMixin, TemplateView):
    """League x material grid of a tournament: requirement, hand-in, deadline and points, with
    a link into each material's config page and a button that sets up the defaults."""

    required_caps = Cap.DOCS_CONFIGURE
    capability_sport = Sport.SOCCER
    template_name = "materials/hub.html"

    def _leagues(self):
        return list(
            self.tournament.leagues.filter(league_type=League.Type.SOCCER).order_by("order", "name")
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self._leagues()
        configs = {
            (c.league_id, c.kind): c
            for c in DocumentConfig.objects.filter(league__in=leagues).exclude(
                kind=DocumentConfig.Kind.DOCUMENT
            )
        }
        handed_in = dict(
            TeamDocument.objects.filter(config__in=configs.values(), submitted_at__isnull=False)
            .values_list("config")
            .annotate(n=Count("pk"))
        )
        late = dict(
            TeamDocument.objects.filter(config__in=configs.values(), late=True)
            .values_list("config")
            .annotate(n=Count("pk"))
        )
        kept_on_time = dict(
            TeamDocument.objects.filter(config__in=configs.values(), late=True)
            .filter(versions__late=False)
            .values_list("config")
            .annotate(n=Count("pk", distinct=True))
        )
        teams = dict(
            League.objects.filter(pk__in=[lg.pk for lg in leagues])
            .annotate(n=Count("teams"))
            .values_list("pk", "n")
        )
        rows = []
        for league in leagues:
            cells = []
            for kind in KINDS:
                config = configs.get((league.pk, kind))
                cells.append(
                    {
                        "kind": kind,
                        "label": CATALOGUE[kind].label,
                        "config": config,
                        "handed_in": handed_in.get(config.pk, 0) if config else 0,
                        "late": late.get(config.pk, 0) if config else 0,
                        "on_time_kept": kept_on_time.get(config.pk, 0) if config else 0,
                    }
                )
            on = [c for c in (cell["config"] for cell in cells) if c is not None and _is_on(c)]
            rows.append(
                {
                    "league": league,
                    "cells": cells,
                    "team_count": teams.get(league.pk, 0),
                    "links_pending": bool(on) and any(c.links_sent_at is None for c in on),
                    "links_sent_at": max(
                        (c.links_sent_at for c in on if c.links_sent_at), default=None
                    ),
                }
            )
        ctx.update(
            {
                "tournament": self.tournament,
                "rows": rows,
                "kinds": [(kind, CATALOGUE[kind].label) for kind in KINDS],
                "conflict_rules": [
                    (key, text, key not in (self.tournament.materials_conflicts_off or []))
                    for key, text in RULES.items()
                ],
                "todo": materials_todo(self.tournament),
                "links_rows": [row for row in rows if row["links_pending"] or row["links_sent_at"]],
                "offers": [
                    (row["league"], offer)
                    for row in rows
                    if (offer := materials_offer(row["league"]))
                ],
                "missing": any(cell["config"] is None for row in rows for cell in row["cells"]),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "conflict_rules":
            return self._save_conflict_rules(request)
        if request.POST.get("action") == "links_sent":
            return self._links_sent(request)
        if request.POST.get("action") == "offers":
            return self._set_up_offers(request)
        deadline, ok = parse_deadline(self.tournament, request.POST.get("deadline"))
        if not ok:
            messages.error(
                request, "The deadline is not a valid date and time; nothing was set up."
            )
            return redirect("materials:hub", slug=self.tournament.slug)
        created = sum(set_up_materials(league, deadline=deadline) for league in self._leagues())
        messages.success(
            request,
            f"Set up {created} material(s) with the defaults." if created else "Nothing to set up.",
        )
        return redirect("materials:hub", slug=self.tournament.slug)

    def _set_up_offers(self, request):
        """One form for every league's offer: each league sets up what was ticked in its own
        block, with its own deadline or else the shared one. Every league is read, so filling
        in several leagues saves all of them."""
        shared, ok = parse_deadline(self.tournament, request.POST.get("deadline"))
        plans = []
        for league in self._leagues():
            wanted = set(request.POST.getlist(f"kinds_{league.pk}")) & {
                item["kind"] for item in materials_offer(league)
            }
            if not wanted:
                continue
            own_raw = (request.POST.get(f"deadline_{league.pk}") or "").strip()
            own, own_ok = parse_deadline(self.tournament, own_raw)
            if not own_ok or (not own_raw and not ok):
                messages.error(
                    request, "A deadline is not a valid date and time; nothing was set up."
                )
                return redirect("materials:hub", slug=self.tournament.slug)
            plans.append((league, wanted, own if own_raw else shared))
        if not plans:
            messages.info(request, "No material was selected, so nothing was set up.")
            return redirect("materials:hub", slug=self.tournament.slug)
        created = sum(set_up_materials(lg, wanted, deadline=dl) for lg, wanted, dl in plans)
        messages.success(
            request,
            f"Set up {created} material(s) for {', '.join(lg.abbrev for lg, _w, _d in plans)}."
            if created
            else "Nothing to set up.",
        )
        return redirect("materials:hub", slug=self.tournament.slug)

    def _links_sent(self, request):
        league = next(
            (lg for lg in self._leagues() if str(lg.pk) == request.POST.get("league")), None
        )
        if league is None:
            raise Http404
        mark_links_sent(league)
        messages.success(request, f"Marked the hand-in links of {league.abbrev} as sent.")
        return redirect("materials:hub", slug=self.tournament.slug)

    @locks_tournament
    def _save_conflict_rules(self, request):
        on = set(request.POST.getlist("rules")) & set(RULES)
        self.tournament.materials_conflicts_off = [rule for rule in RULES if rule not in on]
        self.tournament.save(update_fields=["materials_conflicts_off"])
        messages.success(request, "Reviewer conflict rules saved.")
        return redirect("materials:hub", slug=self.tournament.slug)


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
        model = DocumentConfig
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
        "requirement",
        "hand_in",
        "formats",
        "max_file_mb",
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
        instance = self.instance
        self.fields["formats"].initial = ", ".join(instance.file_formats or DEFAULT_FILE_FORMATS)
        scoring = instance.scoring or {}
        maximum = scoring.get("max_points")
        self.fields["scoring_max_points"].initial = (
            maximum if maximum is not None else instance.ranking_points
        )
        self.fields["unscored"].initial = instance.is_unscored
        self.fields["counts_toward_ranking"].help_text = "Ignored while the submission is unscored."
        self.fields["scoring_bonus_points"].initial = scoring.get("bonus_points")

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
            cleaned.get("hand_in") == DocumentConfig.HandIn.FILE
            and "formats" in cleaned
            and not cleaned["formats"]
        ):
            self.add_error("formats", "Name at least one file format for a file hand-in.")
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

    def save(self, commit=True):
        instance = self.instance
        previous_hand_in = (
            DocumentConfig.objects.filter(pk=instance.pk).values_list("hand_in", flat=True).first()
        )
        unchanged_blocks = _question_shape(self.cleaned_data["blocks_json"]) == _question_shape(
            instance.blocks
        )
        instance.file_formats = self.cleaned_data["formats"]
        instance.enabled = self.cleaned_data["requirement"] != DocumentConfig.Requirement.OFF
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
        if scoring["unscored"]:
            saved.counts_toward_ranking = False
        # A changed hand-in mode with the questions left alone swaps in that mode's questions.
        if previous_hand_in and previous_hand_in != instance.hand_in and unchanged_blocks:
            instance.blocks = blocks_for(instance.kind, instance.hand_in)
        if commit:
            saved.save()
        return saved


def forms_formats():
    from rescue.forms import RescueDocumentFileUploadForm

    return list(RescueDocumentFileUploadForm._FORMAT_RULES)


class MaterialConfigView(RescueDocumentConfigView):
    """One material of one soccer league: settings, team-facing questions and rubric
    points. Reuses the Rescue builder page."""

    template_name = "rescue/document_config.html"
    form_class = MaterialConfigForm

    def _kind(self):
        kind = self.kwargs["kind"]
        if kind not in CATALOGUE:
            raise Http404
        return kind

    def _get_or_create_config(self):
        league = _require_soccer_league(self.league)
        config, _ = ensure_material(league, self._kind(), self.tournament)
        return league, config

    def _existing_config(self):
        league = _require_soccer_league(self.league)
        kind = self._kind()
        config = document_config_for(league, kind)
        if config is None:
            spec = CATALOGUE[kind]
            config = DocumentConfig(
                league=league,
                tournament=self.tournament,
                kind=kind,
                requirement=spec.requirement,
                hand_in=spec.hand_in,
                blocks=blocks_for(kind, spec.hand_in),
            )
        return league, config

    def get(self, request, *args, **kwargs):
        # Opening a material that is not set up shows its defaults unsaved: nothing is
        # created (and so nothing reaches the teams) until the host saves (V4-3).
        league, config = self._existing_config()
        form = self._form_class()(instance=config, tournament=self.tournament)
        return render(request, self.template_name, self._context(league, config, form))

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "load_template":
            league, config = self._get_or_create_config()
            with transaction.atomic():
                dropped = ReviewAssignment.objects.filter(review_block__config=config).count()
                sync_review_blocks(
                    league, rubric_payload(load_template(config.kind)), config=config
                )
                kept = ReviewAssignment.objects.filter(review_block__config=config).count()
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
        return redirect(
            "materials:config",
            slug=self.tournament.slug,
            abbrev=league.abbrev,
            kind=self._kind(),
        )

    def _context(self, league, config, form):
        ctx = super()._context(league, config, form)
        ctx.update(
            {
                "material": True,
                "material_label": CATALOGUE[self._kind()].label,
                "hub_url": reverse("materials:hub", kwargs={"slug": self.tournament.slug}),
                "teams_url": None,
                "not_set_up": config.pk is None,
                "review_links": [
                    (label, review_path(page, self.tournament, league, kind=self._kind()))
                    for label, page in (
                        ("Rubric", "config"),
                        ("Reviewers", "assignments"),
                        ("Status", "status"),
                        ("Review queue", "queue"),
                    )
                ],
                "material_fields": [form[name] for name in MaterialConfigForm.ORDER],
            }
        )
        return ctx


class MaterialsMyReviewsView(TournamentScopedMixin, TemplateView):
    """The signed-in reviewer's soccer materials: for each soccer league they hold a reviewer
    row in, the materials that are on, linking to that material's queue. Like Rescue's page,
    a user with nothing to list gets a 404 (hosts included: their entry is the hub)."""

    template_name = "materials/my_reviews.html"

    def dispatch(self, request, *args, **kwargs):
        from rescue.documents import DocumentReviewer

        self.grants = (
            list(
                DocumentReviewer.objects.filter(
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
        configs = DocumentConfig.objects.filter(league__in=leagues, enabled=True).exclude(
            kind=DocumentConfig.Kind.DOCUMENT
        )
        by_league = {}
        for config in configs.exclude(requirement=DocumentConfig.Requirement.OFF):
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
        DocumentConfig.objects.filter(
            tournament=tournament,
            enabled=True,
            requirement=DocumentConfig.Requirement.REQUIRED,
            league__league_type=League.Type.SOCCER,
        )
        .exclude(kind=DocumentConfig.Kind.DOCUMENT)
        .select_related("league")
        .order_by("league__order", "order", "id")
    )
    if not configs:
        return []
    documents = {
        (d.config_id, d.profile.team_id): d
        for d in TeamDocument.objects.filter(config__in=configs).select_related("profile")
    }
    teams_by_league = {}
    for team in tournament_teams(configs):
        teams_by_league.setdefault(team.league_id, []).append(team)
    buckets = {key: [] for key, _ in TODO_GROUPS}
    for config in configs:
        for team in teams_by_league.get(config.league_id, []):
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
                    "league": config.league,
                    "config": config,
                    "deadline": deadline,
                    "closed": key == "overdue"
                    and config.late_policy == DocumentConfig.LatePolicy.CLOSED,
                }
            )
    for items in buckets.values():
        items.sort(key=lambda i: (i["deadline"] is None, i["deadline"], i["team"].name))
    return [
        {"key": key, "label": label, "items": buckets[key]}
        for key, label in TODO_GROUPS
        if buckets[key]
    ]


def tournament_teams(configs):
    from core.models import Team

    return Team.objects.filter(league_id__in={c.league_id for c in configs}).order_by("name")


class LeagueMaterialsSetupView(CapabilityRequiredMixin, LeagueScopedMixin, View):
    """POST: the explicit "Set up the standard materials for this league" (#402). The offer
    lists what would be created and lets the host untick any; nothing is created otherwise."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        league = _require_soccer_league(self.league)
        offered = {item["kind"] for item in materials_offer(league)}
        wanted = set(request.POST.getlist("kinds")) & offered
        deadline, ok = parse_deadline(self.tournament, request.POST.get("deadline"))
        if not ok:
            messages.error(
                request, "The deadline is not a valid date and time; nothing was set up."
            )
        elif not wanted:
            messages.info(request, "No material was selected, so nothing was set up.")
        else:
            created = set_up_materials(league, wanted, deadline=deadline)
            messages.success(
                request,
                f"Set up {created} material{'s' if created != 1 else ''} for {league.abbrev}."
                if created
                else "Nothing to set up.",
            )
        if request.POST.get("next") == "hub":
            return redirect("materials:hub", slug=self.tournament.slug)
        return redirect("tournament:league_detail", slug=self.tournament.slug, abbrev=league.abbrev)

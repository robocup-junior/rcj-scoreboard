"""The Reviewers tab: hosts assign reviewers to a document (optionally for some teams, or
automatically with ``documents.auto_assign``) and set the reviewer conflict rules."""

from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.db.models import Exists, OuterRef
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.archive import locks_tournament
from core.audit import audit_context
from core.ids import parse_pk
from core.picklists import league_filter_groups
from core.roles import Cap
from core.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.scopes import can
from core.sports import REVIEWERS_LIST
from documents.auto_assign import TARGET, apply_proposal, build_proposal
from documents.conflicts import RULES, conflict_reasons, save_rules, switched_off
from documents.forms import ReviewAssignmentForm
from documents.hub import DocumentsTabMixin
from documents.models import Document, Review, ReviewAssignment, ReviewBlock, Reviewer
from documents.review_changes import reopen_returned
from documents.scoring import covers


def reviewers_path(tournament, *, document=None, sport="") -> str:
    """URL of the Reviewers tab, narrowed to ``document`` (a pk or a ``Document``)."""
    query = {"sport": sport, "document": getattr(document, "pk", document) or ""}
    query = {key: value for key, value in query.items() if value}
    url = reverse("documents:reviewers", kwargs={"slug": tournament.slug})
    return f"{url}?{urlencode(query)}" if query else url


def assignable_documents(leagues) -> list:
    """The documents of ``leagues`` that have a rubric: reviewers are assigned to its sections."""
    return list(
        Document.objects.filter(league__in=leagues, review_blocks__isnull=False)
        .select_related("league")
        .distinct()
        .order_by(models.F("league__order").asc(), "league__name", "order", "id")
    )


def sync_coverage(config) -> None:
    """Keep ``Review.unassigned_at`` in step with the assignments of ``config``: a review of a
    reviewer who is not assigned to its team (only assigned reviewers cover a document) is marked (kept, not counted); one whose reviewer
    covers the team again is cleared and, if the team handed in a newer version meanwhile,
    reopened. Call after every change to the document's assignments."""
    pairs = set(
        ReviewAssignment.objects.filter(review_block__document=config).values_list(
            "reviewer__user_id", "team_id"
        )
    )
    now = timezone.now()
    returned = []
    with transaction.atomic():
        for review in (
            Review.objects.select_for_update()
            .filter(submission__document=config)
            .select_related("submission__document")
        ):
            covered = covers(pairs, review.reviewer_id, review.submission.team_id)
            if covered and review.unassigned_at is not None:
                review.unassigned_at = None
                returned.append(review)
            elif not covered and review.unassigned_at is None:
                review.unassigned_at = now
            else:
                continue
            review.save(update_fields=["unassigned_at", "updated_at"])
        reopen_returned(returned)


def _counting_reviews(user, tournament, sport):
    """The reviews of ``user`` that count in the scores of ``sport``'s leagues: submitted, not
    declared as a conflict, still covered, by a reviewer who holds the role."""
    return Review.objects.filter(
        Exists(
            Reviewer.objects.filter(
                user_id=OuterRef("reviewer_id"),
                league_id=OuterRef("submission__document__league_id"),
            )
        ),
        reviewer=user,
        submitted_at__isnull=False,
        conflict_declared_at__isnull=True,
        unassigned_at__isnull=True,
        submission__submitted_at__isnull=False,
        submission__document__league__tournament=tournament,
        submission__document__league__league_type=sport,
    )


def counting_reviews(user, tournament, sport) -> int:
    """How many reviews by ``user`` count in the scores of ``sport``'s leagues in ``tournament``
    (revoking the sport's reviewer role drops all of them)."""
    return _counting_reviews(user, tournament, sport).count()


def no_longer_count(n) -> str:
    """The warning before something drops ``n`` submitted reviews (empty for none)."""
    if not n:
        return ""
    return f"{n} submitted review{'s' if n != 1 else ''} will no longer count"


class _RemovalPreview:
    """What removing a reviewer's assignments from one document would drop; reads the document's
    assignments and counting reviews once."""

    def __init__(self, config):
        self.rows = list(
            ReviewAssignment.objects.filter(review_block__document=config).values_list(
                "pk", "reviewer_id", "reviewer__user_id", "team_id"
            )
        )
        self.reviews = list(
            Review.objects.filter(
                submission__document=config,
                submitted_at__isnull=False,
                conflict_declared_at__isnull=True,
                unassigned_at__isnull=True,
                submission__submitted_at__isnull=False,
            ).values_list("reviewer_id", "submission__team_id")
        )

    def dropped(self, reviewer, team=None) -> int:
        """``team``: ``None`` every assignment of ``reviewer``, ``"all"`` their all-teams one,
        else a team (or its pk)."""
        team_id = getattr(team, "pk", team)
        gone = {
            pk
            for pk, reviewer_id, _user, assigned_team in self.rows
            if reviewer_id == reviewer.pk
            and (
                team is None
                or (team == "all" and assigned_team is None)
                or (team != "all" and assigned_team == team_id)
            )
        }
        pairs = {(user, t) for pk, _rid, user, t in self.rows if pk not in gone}
        return sum(
            1
            for user_id, review_team in self.reviews
            if user_id == reviewer.user_id and not covers(pairs, user_id, review_team)
        )


def dropped_by_removal(reviewer, config, team=None) -> int:
    """How many submitted, counting reviews by ``reviewer`` (a ``Reviewer``) of ``config`` stop
    counting when their assignment is removed: all of them (``team=None``), the all-teams one
    (``"all"``) or one team's."""
    return _RemovalPreview(config).dropped(reviewer, team)


class AssignmentActions:
    """Assigning reviewers on the Reviewers tab (``ReviewersView``) by document:
    the add row (reviewers + optional teams, a conflict confirmation), remove, and the
    auto-assign preview-then-apply two-step. Saving writes one ``ReviewAssignment`` per rubric
    section, so the score form and status read as before. Needs ``self.leagues()`` (the
    leagues the caller configures documents in), ``self.tournament`` and ``self.sport``, and
    is mixed into a ``TemplateView`` (the preview renders the page)."""

    def _back(self, document=None):
        return redirect(reviewers_path(self.tournament, document=document, sport=self.sport))

    def _document(self, raw) -> Document:
        """The posted document: 404 for none, 403 for one of a league the caller does not
        configure."""
        if parse_pk(raw) is None:
            raise Http404
        config = get_object_or_404(
            Document.objects.select_related("league__tournament"),
            pk=raw,
            tournament=self.tournament,
        )
        if config.league_id not in {league.pk for league in self.leagues(all_sports=True)}:
            raise PermissionDenied
        return config

    def assignment_action(self, request, action):
        """The response for a posted assignment ``action``, ``None`` for any other."""
        handlers = {
            "add": self._add,
            "remove": self._remove,
            "auto_preview": self._auto_preview,
            "auto_apply": self._auto_apply,
        }
        handler = handlers.get(action)
        return handler(request) if handler else None

    def _add(self, request):
        config = self._document(request.POST.get("document"))
        form = ReviewAssignmentForm(request.POST, config=config)
        if not form.is_valid():
            messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
            return self._back(config)
        blocks = list(ReviewBlock.objects.filter(document=config))
        if not blocks:
            messages.error(request, f"{config.name} has no rubric sections to assign yet.")
            return self._back(config)
        reviewers = list(form.cleaned_data["reviewer"])
        teams = list(form.cleaned_data["team"]) or [None]
        # Conflicts of interest first, for the whole batch: one unconfirmed pair stops it.
        confirmed_pairs = set()
        unconfirmed = []
        for reviewer in reviewers:
            real_teams = [t for t in teams if t is not None]
            found = conflict_reasons(reviewer.user, config.league, real_teams) if real_teams else {}
            for team in real_teams:
                reasons = found.get(team.pk, [])
                if not reasons:
                    continue
                if request.POST.get("confirm_conflict") == "1":
                    confirmed_pairs.add((reviewer.pk, team.pk))
                else:
                    unconfirmed.append(
                        f"{reviewer.user.email} has a conflict of interest with {team.name} "
                        f"({'; '.join(reasons)})"
                    )
        if unconfirmed:
            messages.warning(
                request,
                "; ".join(unconfirmed) + ". Tick the confirmation to assign them anyway.",
            )
            return self._back(config)
        created_count = existing = 0
        with transaction.atomic():
            for reviewer in reviewers:
                for team in teams:
                    confirmed = team is not None and (reviewer.pk, team.pk) in confirmed_pairs
                    # The confirmation is in the activity log with the assignment it allowed.
                    with audit_context(
                        additional_data={"conflict_confirmed": {"reviewer": reviewer.user.email}}
                        if confirmed
                        else None
                    ):
                        made = False
                        for block in blocks:
                            _assignment, created = ReviewAssignment.objects.get_or_create(
                                review_block=block,
                                reviewer=reviewer,
                                team=team,
                                defaults={"conflict_confirmed": confirmed},
                            )
                            made = made or created
                    created_count += made
                    existing += not made
        if created_count == 1 and not existing:
            team = teams[0]
            messages.success(
                request,
                f'Assigned {reviewers[0].user.email} to "{config.name}"'
                + (f" for {team.name}." if team else " (all teams)."),
            )
        elif created_count:
            messages.success(request, f"Added {created_count} assignment(s).")
        if created_count and teams == [None]:
            for reviewer in reviewers:
                skipped = len(conflict_reasons(reviewer.user, config.league, None))
                if skipped:
                    messages.info(
                        request,
                        f"{skipped} team(s) are left out for {reviewer.user.email} because of "
                        "a conflict of interest.",
                    )
        sync_coverage(config)
        if existing == 1 and not created_count:
            messages.info(request, "That assignment already exists.")
        elif existing:
            messages.info(request, f"{existing} assignment(s) already existed.")
        return self._back(config)

    def _remove(self, request):
        """Remove a reviewer from a document: the posted ``team`` (a pk, or ``all`` for the
        all-teams assignment) only, or every team when none is posted."""
        config = self._document(request.POST.get("document"))
        raw = request.POST.get("reviewer", "")
        if parse_pk(raw) is None:
            raise Http404
        reviewer = get_object_or_404(Reviewer, pk=parse_pk(raw), league=config.league)
        rows = ReviewAssignment.objects.filter(review_block__document=config).filter(
            reviewer=reviewer
        )
        team = request.POST.get("team", "")
        if team == "all":
            rows = rows.filter(team__isnull=True)
        elif parse_pk(team) is not None:
            rows = rows.filter(team_id=parse_pk(team))
        elif team:
            raise Http404
        with transaction.atomic():
            removed = [assignment.delete() for assignment in rows]
            sync_coverage(config)
        if removed:
            messages.success(request, f"Removed {reviewer.user.email} from {config.name}.")
        else:
            messages.info(request, "That assignment no longer exists.")
        return self._back(config)

    def _auto_preview(self, request):
        """Render the page with the proposal; nothing is saved."""
        config = self._document(request.POST.get("document"))
        return self.render_to_response(self.get_context_data(proposal=build_proposal(config)))

    def _auto_apply(self, request):
        """Save the auto-assignment, recomputed now: the posted page proves nothing."""
        config = self._document(request.POST.get("document"))
        if not ReviewBlock.objects.filter(document=config).exists():
            messages.error(request, f"{config.name} has no rubric sections to assign yet.")
            return self._back(config)
        proposal = build_proposal(config)
        created = apply_proposal(proposal)
        sync_coverage(config)
        if created:
            messages.success(request, f"Auto-assigned {created} reviewer-team pair(s).")
        else:
            messages.info(
                request, "Nothing to assign: every team is covered or nobody is eligible."
            )
        if proposal.short:
            messages.warning(
                request,
                f"{len(proposal.short)} team(s) still have fewer than {TARGET} reviewers.",
            )
        return self._back(config)

    def assignment_context(self) -> dict:
        """The assignment half of the tab: the league and document filters, the add row for the
        chosen document, and who reviews which team in the filtered scope."""
        leagues = self.leagues()
        mine = {league.pk for league in leagues}
        spec = FilterSpec(
            key=sport_key(REVIEWERS_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within=mine),
                "document": lambda raw: (
                    raw
                    if parse_pk(raw) is not None
                    and Document.objects.filter(pk=parse_pk(raw), league__in=mine).exists()
                    else None
                ),
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        state = resolve_filters(self.request, self.tournament, spec)
        league_ids = {league.pk for league in state.values.get("league", [])}
        documents = assignable_documents(
            [league for league in leagues if not league_ids or league.pk in league_ids]
        )
        chosen = next((d for d in documents if str(d.pk) == state.values.get("document")), None)
        if chosen is None:
            state.values.pop("document", None)  # a saved document the league filter leaves out
            if len(documents) == 1:
                chosen = documents[0]
        scope = [chosen] if chosen else documents
        assignments = (
            ReviewAssignment.objects.filter(review_block__document__in=scope)
            .select_related("review_block__document__league", "reviewer__user", "team")
            .order_by(
                "review_block__document__league__order",
                "review_block__document__order",
                "review_block__document_id",
                "reviewer__user__email",
                "team__name",
                "review_block__order",
            )
        )
        # One row per document and reviewer, listing their teams (a team once, whatever the
        # number of sections).
        grouped: dict[tuple, dict] = {}
        for assignment in assignments:
            document = assignment.review_block.document
            row = grouped.setdefault(
                (document.pk, assignment.reviewer_id),
                {"document": document, "reviewer": assignment.reviewer, "all_teams": False},
            )
            row.setdefault("teams", {})
            if assignment.team_id is None:
                row["all_teams"] = True
            else:
                entry = row["teams"].setdefault(
                    assignment.team_id, {"team": assignment.team, "conflict_confirmed": False}
                )
                entry["conflict_confirmed"] |= assignment.conflict_confirmed
        rows = []
        previews = {}
        for row in grouped.values():
            row["teams"] = list(row["teams"].values())
            preview = previews.setdefault(row["document"].pk, _RemovalPreview(row["document"]))
            row["drop_text"] = no_longer_count(preview.dropped(row["reviewer"]))
            for entry in row["teams"]:
                entry["drop_text"] = no_longer_count(
                    preview.dropped(row["reviewer"], entry["team"])
                )
            rows.append(row)
        everything = ReviewAssignment.objects.filter(review_block__document__league__in=leagues)
        total = everything.values("review_block__document_id", "reviewer_id").distinct().count()
        return {
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=total,
                noun="assignment",
                choices=(
                    (
                        "document",
                        "Document",
                        {str(d.pk): f"{d.league.abbrev} · {d.name}" for d in documents},
                    ),
                ),
            ),
            "league_groups": league_filter_groups(leagues),
            "selected_leagues": sorted(league_ids),
            "documents": documents,
            "document": chosen,
            "assignments": rows,
            # Only assigned reviewers cover a document: these have nobody who can review them.
            "unassigned_documents": [
                d for d in scope if d.pk not in {row["document"].pk for row in rows}
            ],
            "add_form": ReviewAssignmentForm(config=chosen) if chosen else None,
        }


class ReviewersView(AssignmentActions, DocumentsTabMixin, TemplateView):
    """The Reviewers tab: assignments of the document chosen with ``?league=`` and
    ``?document=``, the add row, auto-assign and the reviewer conflict rules."""

    template_name = "documents/reviewers.html"
    active_tab = "reviewers"

    @cached_property
    def can_set_rules(self) -> bool:
        """The conflict rules are tournament-wide: hosts and site admins only."""
        return can(self.request.user, self.tournament, Cap.TOURNAMENT_SETTINGS)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(self.assignment_context())
        ctx["can_set_rules"] = self.can_set_rules
        off = switched_off(self.tournament)
        ctx["conflict_rules"] = [(key, text, key not in off) for key, text in RULES.items()]
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        response = self.assignment_action(request, action)
        if response is not None:
            return response
        if action != "rules":
            raise Http404
        if not self.can_set_rules:
            raise PermissionDenied
        save_rules(self.tournament, set(request.POST.getlist("rules")) & set(RULES))
        messages.success(request, "Reviewer conflict rules saved.")
        return redirect("documents:reviewers", slug=self.tournament.slug)

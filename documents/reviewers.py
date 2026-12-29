"""The Reviewers tab: hosts assign reviewers to a document (optionally for some teams, or
automatically with ``documents.auto_assign``) and set the reviewer conflict rules."""

from urllib.parse import urlencode

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import models, transaction
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.utils.translation import gettext as _
from django.views.generic import TemplateView

from core.activity.audit import audit_context
from core.archive import locks_tournament
from core.ids import parse_pk
from core.roles import Cap
from core.scopes import can
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from documents.auto_assign import TARGET, apply_proposal, build_proposal
from documents.conflicts import RULES, conflict_reasons, save_rules, switched_off
from documents.coverage import (
    RemovalPreview,
    no_longer_count,
    sync_coverage,
)
from documents.forms import ReviewAssignmentForm
from documents.hub import DocumentsTabMixin
from documents.models import Document, ReviewAssignment, ReviewBlock, Reviewer, ReviewOffer
from documents.nav import REVIEWERS_LIST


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

    def _refuse_without_rubric(self, request, config):
        messages.error(
            request,
            _("%(name)s has no rubric sections to assign yet.") % {"name": config.name},
        )
        return self._back(config)

    def _add(self, request):
        config = self._document(request.POST.get("document"))
        form = ReviewAssignmentForm(request.POST, config=config)
        if not form.is_valid():
            messages.error(request, "; ".join(e for errs in form.errors.values() for e in errs))
            return self._back(config)
        blocks = list(ReviewBlock.objects.filter(document=config))
        if not blocks:
            return self._refuse_without_rubric(request, config)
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
                        _("%(email)s has a conflict of interest with %(team)s (%(reasons)s)")
                        % {
                            "email": reviewer.user.email,
                            "team": team.name,
                            "reasons": "; ".join(reasons),
                        }
                    )
        if unconfirmed:
            messages.warning(
                request,
                _("%(conflicts)s. Tick the confirmation to assign them anyway.")
                % {"conflicts": "; ".join(unconfirmed)},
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
                            assignment, created = ReviewAssignment.objects.get_or_create(
                                review_block=block,
                                reviewer=reviewer,
                                team=team,
                                defaults={"conflict_confirmed": confirmed},
                            )
                            if confirmed and not assignment.conflict_confirmed:
                                # Ticking the box on an assignment that exists lifts its conflict.
                                assignment.conflict_confirmed = True
                                assignment.save(update_fields=["conflict_confirmed"])
                                created = True
                            made = made or created
                    created_count += made
                    existing += not made
        if created_count == 1 and not existing:
            team = teams[0]
            names = {"email": reviewers[0].user.email, "document": config.name}
            if team:
                text = _('Assigned %(email)s to "%(document)s" for %(team)s.') % {
                    **names,
                    "team": team.name,
                }
            else:
                text = _('Assigned %(email)s to "%(document)s" (all teams).') % names
            messages.success(request, text)
        elif created_count:
            messages.success(
                request, _("Added %(count)s assignment(s).") % {"count": created_count}
            )
        if created_count and teams == [None]:
            for reviewer in reviewers:
                skipped = len(conflict_reasons(reviewer.user, config.league, None))
                if skipped:
                    messages.info(
                        request,
                        _(
                            "%(count)s team(s) are left out for %(email)s because of a conflict "
                            "of interest."
                        )
                        % {"count": skipped, "email": reviewer.user.email},
                    )
        sync_coverage(config)
        if existing == 1 and not created_count:
            messages.info(request, _("That assignment already exists."))
        elif existing:
            messages.info(
                request, _("%(count)s assignment(s) already existed.") % {"count": existing}
            )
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
            messages.success(
                request,
                _("Removed %(email)s from %(name)s.")
                % {"email": reviewer.user.email, "name": config.name},
            )
        else:
            messages.info(request, _("That assignment no longer exists."))
        return self._back(config)

    def _auto_preview(self, request):
        """Render the page with the proposal; nothing is saved."""
        config = self._document(request.POST.get("document"))
        return self.render_to_response(self.get_context_data(proposal=build_proposal(config)))

    def _auto_apply(self, request):
        """Save the auto-assignment, recomputed now: the posted page proves nothing."""
        config = self._document(request.POST.get("document"))
        if not ReviewBlock.objects.filter(document=config).exists():
            return self._refuse_without_rubric(request, config)
        proposal = build_proposal(config)
        created = apply_proposal(proposal)
        sync_coverage(config)
        if created:
            messages.success(
                request,
                _("Auto-assigned %(count)s reviewer-team pair(s).") % {"count": created},
            )
        else:
            messages.info(
                request, _("Nothing to assign: every team is covered or nobody is eligible.")
            )
        if proposal.short:
            messages.warning(
                request,
                _("%(count)s team(s) still have fewer than %(target)s reviewers.")
                % {"count": len(proposal.short), "target": TARGET},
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
        # How many of each document the reviewers said they can review (Ruling AX).
        offered = {
            (user_id, doc_id): count
            for user_id, doc_id, count in ReviewOffer.objects.filter(
                document__in=scope, person__tournament=self.tournament
            ).values_list("person__user_id", "document_id", "count")
        }
        for row in grouped.values():
            row["offered"] = offered.get((row["reviewer"].user_id, row["document"].pk))
            row["teams"] = list(row["teams"].values())
            preview = previews.setdefault(row["document"].pk, RemovalPreview(row["document"]))
            row["drop_text"] = no_longer_count(preview.dropped(row["reviewer"]))
            for entry in row["teams"]:
                entry["drop_text"] = no_longer_count(
                    preview.dropped(row["reviewer"], entry["team"])
                )
            rows.append(row)
        everything = ReviewAssignment.objects.filter(review_block__document__league__in=leagues)
        total = everything.values("review_block__document_id", "reviewer_id").distinct().count()
        document_labels = {str(d.pk): f"{d.league.abbrev} · {d.name}" for d in documents}
        return {
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=total,
                noun="assignment",
                choices=(("document", _("Document"), document_labels),),
            ),
            "league_groups": league_filter_groups(leagues),
            "selected_leagues": sorted(league_ids),
            "document_choices": [("", _("All documents")), *document_labels.items()],
            "documents": documents,
            "document": chosen,
            "assignments": rows,
            # Only assigned reviewers cover a document: these have nobody who can review them.
            "unassigned_documents": [
                f"{d.name} ({d.league.abbrev})"
                for d in scope
                if d.pk not in {row["document"].pk for row in rows}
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
        messages.success(request, _("Reviewer conflict rules saved."))
        return self._back()

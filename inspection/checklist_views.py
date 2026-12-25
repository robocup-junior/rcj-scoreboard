"""The Checklists tab of the inspection hub and the checklist editor.

The tab is the Templates tab of Documents for checklists (``documents.type_views``): a card to
create a checklist, a saved filter bar, this tournament's checklists and the site library to copy
from. Recorded inspections are frozen against a checklist version, so editing or deleting never
changes a record (deleting only hides the checklist)."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Max
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.ids import parse_pk
from core.web.library_views import copy_to_tournament, library_card, posted_row
from core.web.post_actions import PostActions
from core.web.saved_filters import clean_text
from inspection import checklists as lists
from inspection.editor import ChecklistEditor
from inspection.hub import InspectionScopeMixin, InspectionTabMixin
from inspection.library import LIBRARY
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.nav import CHECKLISTS_LIST, HUB_SPORTS
from inspection.points import PointError, users_of


class _Base(TournamentLockedPostMixin, InspectionScopeMixin, TemplateView):
    def list_url(self):
        return self.url("inspection:checklists")

    def checklist(self):
        return get_object_or_404(
            ChecklistTemplate, pk=self.kwargs["pk"], tournament=self.tournament, archived=False
        )

    def require_change(self, checklist):
        if not lists.can_change(checklist, self.staff):
            raise PermissionDenied(
                "Changing this checklist requires permission to configure its sport and every "
                "league using it."
            )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["list_url"] = self.list_url()
        return ctx


class ChecklistListView(_Base, PostActions, InspectionTabMixin):
    """The tab: the tournament's checklists and the library they are copied from."""

    template_name = "inspection/checklists.html"
    active_tab = "checklists"
    default_action = "create"

    def tournament_checklists(self):
        return LIBRARY.rows(self.tournament)

    def listed_sports(self):
        """The sports the page lists: ``?sport=`` when the caller configures it (else 403), else
        every hub sport the caller configures."""
        allowed = [sport for sport in HUB_SPORTS if lists.configures(self.staff, sport)]
        if not self.sport:
            return allowed
        if self.sport not in allowed:
            raise PermissionDenied("You do not configure inspections for that sport.")
        return [self.sport]

    def listed_checklists(self):
        return self.tournament_checklists().filter(sport__in=self.listed_sports())

    def library(self):
        return LIBRARY.rows().filter(sport__in=self.listed_sports())

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        spec, state = self.saved_filter(CHECKLISTS_LIST, q=clean_text, league=self.clean_leagues)
        everything = self.listed_checklists()
        shown, library = everything, self.library()
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
            library = library.filter(name__icontains=state.values["q"])
        if "league" in state.values:
            chosen = state.values["league"]
            used = InspectionPoint.objects.filter(league__in=chosen, active=True).values(
                "checklist"
            )
            shown = shown.filter(pk__in=used)
            library = library.filter(sport__in={league.league_type for league in chosen})
        shown = list(
            shown.select_related("source")
            .annotate(item_count=Count("items", distinct=True), latest=Max("versions__number"))
            .order_by("sport", "name")
        )
        changeable = lists.changeable(shown, self.staff)
        users = users_of([checklist.pk for checklist in shown])
        rows = [
            {
                "checklist": checklist,
                "url": self.edit_url(checklist.pk),
                "can_change": checklist.pk in changeable,
                "item_count": checklist.item_count,
                "latest": checklist.latest,
                "users": users.get(checklist.pk, []),
            }
            for checklist in shown
        ]
        allowed = self.listed_sports()
        sports = [(s.value, s.label) for s in HUB_SPORTS if s in allowed]
        if ctx.get("delete"):  # the red box goes under its checklist's row, else below the list
            box = ctx["delete"]
            box["in_rows"] = any(row["checklist"].pk == box["checklist"].pk for row in rows)
        ctx.update(
            checklists=rows,
            library=library_card(
                library,
                everything,
                {"Sport": ChecklistTemplate.get_sport_display},
                copy_url=lambda copy: self.edit_url(copy.pk),
                original_url=lambda c: reverse("inspection:library_edit", kwargs={"pk": c.pk}),
            ),
            new_for_choices=sports,
            new_for=self.sport or sports[0][0],
            archived=self.tournament.is_archived,
            is_site_admin=self.request.user.is_superuser,
            **self.filter_bar(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="checklist",
            ),
        )
        return ctx

    def _own(self, request):
        checklist = posted_row(request, "checklist", self.tournament_checklists())
        if checklist is None:
            raise Http404
        return checklist

    def do_create(self, request):
        name = (request.POST.get("name") or "").strip()
        sport = request.POST.get("league_type", "")
        if sport not in [s.value for s in HUB_SPORTS]:
            sport = self.sport or self.listed_sports()[0]
        if sport not in self.listed_sports():
            raise PermissionDenied("You do not configure inspections for that sport.")
        try:
            checklist = lists.create_checklist(self.tournament, name=name, sport=sport)
        except (ValueError, TypeError) as exc:
            messages.error(request, str(exc))
            return redirect(self.list_url())
        messages.success(request, f"Made {checklist.name}. Assign it to a point on the Setup tab.")
        return redirect(self.edit_url(checklist.pk))

    def do_copy(self, request):
        site = posted_row(request, "checklist", self.library())
        copy_to_tournament(request, LIBRARY, site, self.tournament, "checklist")
        return redirect(self.list_url())

    def do_copy_checklist(self, request):
        original = self._own(request)
        # Opening another sport's checklist is fine; its copy is made in a sport the caller
        # configures, so they can edit, list and use it.
        allowed = self.listed_sports()
        if not allowed:
            raise PermissionDenied("You do not configure inspections.")
        copy = lists.create_checklist(
            self.tournament,
            name=lists.copy_name(self.tournament, original),
            sport=original.sport if original.sport in allowed else allowed[0],
            copy_of=original,
        )
        messages.success(request, f"Made {copy.name}: same items, used by no league.")
        return redirect(self.list_url())

    def do_update_from_library(self, request):
        checklist = self._own(request)
        self.require_change(checklist)
        if checklist.source_id is None:
            raise Http404
        LIBRARY.update(checklist)
        messages.success(request, f"{checklist.name} now matches the library version.")
        return redirect(self.list_url())

    def do_delete(self, request):
        """An unused checklist is deleted at once (the page asked in the shared dialog). One in
        use answers with the red box first: the leagues that use it switch to the checklist
        picked there ("replacement"), or to No inspections."""
        checklist = self._own(request)
        self.require_change(checklist)
        if not lists.points_using(checklist):
            lists.archive_checklist(checklist)
            messages.success(request, f"Deleted {checklist.name}.")
            return redirect(self.list_url())
        raw = request.POST.get("replacement")
        if raw is None:
            return self._delete_box(checklist)
        replacement_id = None if raw == "none" else (parse_pk(raw) or 0)
        try:
            switched, replacement = lists.delete_in_use(checklist, replacement_id)
        except PointError as exc:
            return self._delete_box(checklist, error=str(exc))
        text = f"Deleted {checklist.name}."
        if replacement is None and switched:
            verb = "has" if switched == 1 else "have"
            text += f" {switched} league{pluralize(switched)} now {verb} No inspections."
        messages.success(request, text)
        return redirect(self.list_url())

    def _delete_box(self, checklist, error=""):
        """The list with the red box for deleting ``checklist``, which leagues use."""
        using = lists.points_using(checklist)
        box = {
            "checklist": checklist,
            "users": list(dict.fromkeys(point.league.abbrev for point in using)),
            "records": Inspection.objects.filter(checklist_version__checklist=checklist).count(),
            # "No inspections" first, and picked to start with; then the same sport's others.
            "choices": [
                ("none", "No inspections"),
                *((c.pk, c.name) for c in lists.replacement_choices(checklist)),
            ],
            "points": using,
            "error": error,
        }
        return self.render_to_response(
            self.get_context_data(delete=box), status=400 if error else 200
        )


class ChecklistEditView(_Base):
    """The editor: the name and every item in one form, saved at once."""

    template_name = "inspection/checklist_edit.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        ctx.update(
            checklist=checklist,
            can_change=lists.can_change(checklist, self.staff),
            editor=kwargs.get("editor") or ChecklistEditor(checklist),
            users=users_of([checklist.pk]).get(checklist.pk, []),
            update_source=checklist.source,
            cancel_url=self.list_url(),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        checklist = self.checklist()
        self.require_change(checklist)
        editor = ChecklistEditor(checklist, request.POST)
        if editor.conflict:
            return self.render_to_response(self.get_context_data(editor=editor), status=409)
        if request.POST.get("action") == "update_from_library":
            if checklist.source_id is None:
                return HttpResponseBadRequest("This checklist is not a copy of a library one.")
            LIBRARY.update(checklist)
            messages.success(request, f"Updated from {checklist.source.name} in the library.")
            return redirect(self.edit_url(checklist.pk))
        if not editor.is_valid():
            context = self.get_context_data(editor=editor)
            return self.render_to_response(context, status=400)
        editor.save()
        messages.success(request, f"Saved {editor.name}.")
        return redirect(self.list_url())

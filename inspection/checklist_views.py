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
from core.picklists import league_filter_groups
from core.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from inspection import checklists as lists
from inspection.editor import ChecklistEditor
from inspection.hub import InspectionScopeMixin, InspectionTabMixin
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.nav import CHECKLISTS_LIST, HUB_SPORTS
from inspection.templates_lib import copy_to_tournament, library_rows, update_from_library

MAX_LEAGUES_NAMED = 3


class _EditLink:
    """The link to a checklist's editor, carrying ``?sport=``."""

    def edit_url(self, pk):
        return (
            reverse("inspection:checklist_edit", kwargs={"slug": self.tournament.slug, "pk": pk})
            + self.sport_query()
        )


class _Base(_EditLink, TournamentLockedPostMixin, InspectionScopeMixin, TemplateView):
    def list_url(self):
        return reverse("inspection:checklists", kwargs={"slug": self.tournament.slug}) + (
            self.sport_query()
        )

    def checklist(self):
        return get_object_or_404(
            ChecklistTemplate, pk=self.kwargs["pk"], tournament=self.tournament, archived=False
        )

    def require_change(self, checklist):
        if not lists.can_change(checklist, self.staff):
            raise PermissionDenied(
                "Changing this checklist requires permission to configure every league using it."
            )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["list_url"] = self.list_url()
        ctx["settings_url"] = reverse("inspection:setup", kwargs={"slug": self.tournament.slug}) + (
            self.sport_query()
        )
        return ctx


class ChecklistListView(_Base, InspectionTabMixin):
    """The tab: the tournament's checklists and the library they are copied from."""

    template_name = "inspection/checklists.html"
    active_tab = "checklists"

    def filter_spec(self, mine):
        return FilterSpec(
            key=sport_key(CHECKLISTS_LIST, self.sport),
            fields={"q": clean_text, "league": leagues_cleaner(self.tournament, within=mine)},
            multi=frozenset({"league"}),
            carry=("sport",),
        )

    def tournament_checklists(self):
        return ChecklistTemplate.objects.filter(tournament=self.tournament, archived=False)

    def sports(self):
        """The sports the page lists: ``?sport=`` when the caller configures it (else 403), else
        every hub sport the caller configures."""
        allowed = [sport for sport in HUB_SPORTS if lists.configures(self.staff, sport)]
        if not self.sport:
            return allowed
        if self.sport not in allowed:
            raise PermissionDenied("You do not configure inspections for that sport.")
        return [self.sport]

    def listed_checklists(self):
        return self.tournament_checklists().filter(sport__in=self.sports())

    def library(self):
        return library_rows().filter(sport__in=self.sports())

    def in_use(self, checklist):
        """What stops ``checklist`` from being deleted ("" when nothing does)."""
        users = lists.used_by(checklist)
        if users:
            named = f" ({', '.join(users)})" if len(users) <= MAX_LEAGUES_NAMED else ""
            return f"In use by {len(users)} league{'s' if len(users) != 1 else ''}{named}"
        if InspectionPoint.objects.filter(checklist=checklist).exists():
            return "Used by switched-off points"
        return ""

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        spec = self.filter_spec({league.pk for league in leagues})
        state = resolve_filters(self.request, self.tournament, spec)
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
        rows = [
            {
                "checklist": checklist,
                "url": self.edit_url(checklist.pk),
                "in_use": self.in_use(checklist),
                "can_change": lists.can_change(checklist, self.staff),
                "item_count": checklist.item_count,
                "latest": checklist.latest,
                "users": lists.used_by(checklist),
            }
            for checklist in shown.select_related("source")
            .annotate(item_count=Count("items", distinct=True), latest=Max("versions__number"))
            .order_by("sport", "name")
        ]
        copies = {c.source_id: c for c in everything if c.source_id}
        library_rows_ = [
            {
                "row": site,
                "copy": copies.get(site.pk),
                "copy_url": self.edit_url(copies[site.pk].pk) if site.pk in copies else "",
                "original_url": reverse("inspection:library_edit", kwargs={"pk": site.pk}),
            }
            for site in library
        ]
        allowed = self.sports()
        sports = [(s.value, s.label) for s in HUB_SPORTS if s in allowed]
        ctx.update(
            checklists=rows,
            library=library_rows_,
            new_for_choices=sports,
            new_for=self.sport or sports[0][0],
            archived=self.tournament.is_archived,
            is_site_admin=self.request.user.is_superuser,
            league_groups=league_filter_groups(leagues),
            selected_leagues=sorted(lg.pk for lg in state.values.get("league", [])),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="checklist",
            ),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        action = request.POST.get("action", "create")
        handler = {
            "create": self._create,
            "copy": self._copy_library,
            "copy_checklist": self._copy_checklist,
            "update_from_library": self._update,
            "delete": self._delete,
        }.get(action)
        if handler is None:
            return HttpResponseBadRequest("Unknown action.")
        return handler(request)

    def _own(self, request):
        pk = parse_pk(request.POST.get("checklist", ""))
        checklist = self.tournament_checklists().filter(pk=pk or 0).first()
        if checklist is None:
            raise Http404
        return checklist

    def _create(self, request):
        name = (request.POST.get("name") or "").strip()
        sport = request.POST.get("league_type", "")
        if sport not in [s.value for s in HUB_SPORTS]:
            sport = self.sport or self.sports()[0]
        if sport not in self.sports():
            raise PermissionDenied("You do not configure inspections for that sport.")
        try:
            checklist = lists.create_checklist(self.tournament, name=name, sport=sport)
        except (ValueError, TypeError) as exc:
            messages.error(request, str(exc))
            return redirect(self.list_url())
        messages.success(request, f"Made {checklist.name}. Assign it to a point on the Setup tab.")
        return redirect(self.edit_url(checklist.pk))

    def _copy_library(self, request):
        site = self.library().filter(pk=parse_pk(request.POST.get("checklist", "")) or 0).first()
        if site is None:
            messages.error(request, "That checklist is not in the library.")
            return redirect(self.list_url())
        if self.tournament_checklists().filter(source=site).exists():
            messages.info(request, f"{site.name} is already copied to this tournament.")
        else:
            copy_to_tournament([site], self.tournament)
            messages.success(request, f"Copied {site.name} to this tournament.")
        return redirect(self.list_url())

    def _copy_checklist(self, request):
        original = self._own(request)
        copy = lists.create_checklist(
            self.tournament,
            name=lists.copy_name(self.tournament, original),
            sport="",
            copy_of=original,
        )
        messages.success(request, f"Made {copy.name}: same items, used by no league.")
        return redirect(self.list_url())

    def _update(self, request):
        checklist = self._own(request)
        self.require_change(checklist)
        if checklist.source_id is None:
            raise Http404
        update_from_library(checklist)
        messages.success(request, f"{checklist.name} now matches the library version.")
        return redirect(self.list_url())

    def _delete(self, request):
        checklist = self._own(request)
        self.require_change(checklist)
        used = self.in_use(checklist)
        if used:
            messages.error(request, f"{checklist.name} cannot be deleted: {used}.")
        else:
            lists.archive_checklist(checklist, None, no_inspections=False)
            messages.success(request, f"Deleted {checklist.name}.")
        return redirect(self.list_url())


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
            users=lists.used_by(checklist),
            update_source=checklist.source,
            cancel_url=self.list_url(),
            delete_url=reverse(
                "inspection:checklist_delete",
                kwargs={"slug": self.tournament.slug, "pk": checklist.pk},
            )
            + self.sport_query(),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        checklist = self.checklist()
        self.require_change(checklist)
        if request.POST.get("action") == "update_from_library":
            if checklist.source_id is None:
                return HttpResponseBadRequest("This checklist is not a copy of a library one.")
            update_from_library(checklist)
            messages.success(request, f"Updated from {checklist.source.name} in the library.")
            return redirect(self.edit_url(checklist.pk))
        editor = ChecklistEditor(checklist, request.POST)
        if not editor.is_valid():
            context = self.get_context_data(editor=editor)
            return self.render_to_response(context, status=400)
        editor.save()
        messages.success(request, f"Saved {editor.name}.")
        return redirect(self.list_url())


class ChecklistDeleteView(_Base):
    """Delete a checklist that leagues use: they switch to another checklist or to none."""

    template_name = "inspection/checklist_delete.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        ctx["can_change"] = lists.can_change(checklist, self.staff)
        point_rows = list(
            InspectionPoint.objects.filter(checklist=checklist, active=True).select_related(
                "league"
            )
        )
        records = Inspection.objects.filter(checklist_version__checklist=checklist).count()
        users = lists.used_by(checklist)
        ctx.update(
            checklist=checklist,
            users=users,
            disabled_points=[
                {"name": point.name, "league": point.league.abbrev} for point in point_rows
            ],
            show_league=len(users) > 1,
            records=records,
            others=ChecklistTemplate.objects.filter(tournament=self.tournament, archived=False)
            .exclude(pk=checklist.pk)
            .order_by("sport", "name"),
            in_use=bool(point_rows) or InspectionPoint.objects.filter(checklist=checklist).exists(),
            error=kwargs.get("error", ""),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        checklist = self.checklist()
        self.require_change(checklist)
        replacement = None
        raw = request.POST.get("replacement", "")
        no_inspections = raw == "none"
        if raw and not no_inspections:
            replacement = get_object_or_404(
                ChecklistTemplate,
                pk=int(raw) if raw.isdigit() else 0,
                tournament=self.tournament,
                archived=False,
            )
        try:
            switched = lists.archive_checklist(
                checklist, replacement, no_inspections=no_inspections
            )
        except ValueError as exc:
            return self.render_to_response(self.get_context_data(error=str(exc)), status=400)
        text = f"Deleted {checklist.name}."
        if switched and no_inspections:
            verb = "has" if switched == 1 else "have"
            text += f" {switched} league{pluralize(switched)} now {verb} No inspections."
        elif switched:
            verb = "uses" if switched == 1 else "use"
            text += f" {switched} league{pluralize(switched)} now {verb} {replacement}."
        messages.success(request, text)
        return redirect(self.list_url())

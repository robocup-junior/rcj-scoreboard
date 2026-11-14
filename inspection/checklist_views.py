"""The Checklists tab of the inspection hub: the tournament's checklists, create (from the site
library, as a copy, blank), the item editor, copy and delete. Recorded inspections are frozen
against a checklist version, so editing or deleting never changes a record (deleting only hides
the checklist)."""

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Max
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.models import League
from core.picklists import league_filter_groups
from core.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from inspection import checklists as lists
from inspection.hub import InspectionScopeMixin, InspectionTabMixin
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.nav import CHECKLISTS_LIST
from inspection.templates_lib import (
    copy_one,
    copy_to_tournament,
    library_rows,
    update_from_library,
)

KINDS = {"template": "From a template", "copy": "Copy of an existing checklist", "blank": "Blank"}
SUBLINES = {
    "template": "Start from the site library",
    "copy": "Same items, new name",
    "blank": "Add every item yourself",
}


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


class ChecklistListView(_EditLink, InspectionTabMixin, TemplateView):
    http_method_names = ["get", "head", "options"]
    template_name = "inspection/checklists.html"
    active_tab = "checklists"

    def filter_spec(self, mine):
        return FilterSpec(
            key=sport_key(CHECKLISTS_LIST, self.sport),
            fields={"league": leagues_cleaner(self.tournament, within=mine)},
            multi=frozenset({"league"}),
            carry=("sport",),
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        mine = {league.pk for league in leagues}
        spec = self.filter_spec(mine)
        state = resolve_filters(self.request, self.tournament, spec)
        everything = ChecklistTemplate.objects.filter(tournament=self.tournament, archived=False)
        if self.sport:
            everything = everything.filter(sport__in=["", self.sport])
        shown = everything
        if "league" in state.values:
            used = InspectionPoint.objects.filter(
                league__in=state.values["league"], active=True
            ).values("checklist")
            shown = shown.filter(pk__in=used)
        rows = list(
            shown.annotate(
                item_count=Count("items", distinct=True), latest=Max("versions__number")
            ).order_by("name")
        )
        own_types = [lg.league_type for lg in leagues]
        labels = dict(League.Type.choices)
        groups: dict[str, list] = {}
        for row in rows:
            row.users = lists.used_by(row)
            row.can_change = lists.can_change(row, self.staff)
            row.all_leagues = bool(leagues) and len(row.users) == len(leagues)
            row.assign_url = (
                reverse("inspection:setup", kwargs={"slug": self.tournament.slug})
                + f"?assign={row.pk}"
                + (f"&sport={self.sport}" if self.sport else "")
            )
            row.edit_url = self.edit_url(row.pk)
            groups.setdefault(row.sport, []).append(row)
        order = sorted(
            groups,
            key=lambda t: (
                t not in own_types,
                own_types.index(t) if t in own_types else 0,
                labels.get(t, t),
            ),
        )
        ctx.update(
            groups=[(labels.get(t, t), groups[t]) for t in order],
            kinds=[(k, label, SUBLINES[k]) for k, label in KINDS.items()],
            league_count=len(leagues),
            own_type_label=", ".join(dict.fromkeys(labels[t] for t in own_types if t in labels)),
            league_groups=league_filter_groups(leagues),
            selected_leagues=sorted(lg.pk for lg in state.values.get("league", [])),
            rows=len(rows),
            **filter_bar_context(
                spec, state, shown=len(rows), total=everything.count(), noun="checklist"
            ),
        )
        return ctx


class ChecklistCreateView(_Base):
    template_name = "inspection/checklist_new.html"

    @property
    def kind(self):
        kind = self.kwargs["kind"]
        if kind not in KINDS:
            raise Http404
        return kind

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            kind=self.kind,
            title={
                "template": "New checklist from a template",
                "copy": "New checklist as a copy",
                "blank": "New blank checklist",
            }[self.kind],
            templates=library_rows(),
            library_url=reverse("inspection:library") if self.request.user.is_superuser else "",
            league_types=League.Type.choices,
            sources=ChecklistTemplate.objects.filter(
                tournament=self.tournament, archived=False
            ).order_by("sport", "name"),
            form=kwargs.get("form") or {},
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        data = request.POST
        try:
            if self.kind == "template":
                checklist = self._copy_from_library(data)
            else:
                copy_of = None
                if self.kind == "copy":
                    copy_of = get_object_or_404(
                        ChecklistTemplate,
                        pk=int(data.get("source") or 0),
                        tournament=self.tournament,
                        archived=False,
                    )
                checklist = lists.create_checklist(
                    self.tournament,
                    name=data.get("name", ""),
                    sport=data.get("league_type", ""),
                    copy_of=copy_of,
                )
        except (ValueError, TypeError) as exc:
            context = self.get_context_data(form=dict(data.items()), error=str(exc))
            return self.render_to_response(context, status=400)
        messages.success(request, f"Made {checklist.name}. Assign it to a point on the Setup tab.")
        return redirect(self.edit_url(checklist.pk))

    def _copy_from_library(self, data):
        """A copy of the site library row picked in the form, named ``name`` when given."""
        pk = data.get("template", "")
        row = library_rows().filter(pk=int(pk) if pk.isdigit() else 0).first()
        if row is None:
            raise ValueError("Pick a template.")
        name = " ".join(data.get("name", "").split())
        if name:
            return copy_one(row, self.tournament, lists._free_name(self.tournament, name))
        [checklist] = copy_to_tournament([row], self.tournament)
        return checklist


class ChecklistEditView(_Base):
    template_name = "inspection/checklist_edit.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        ctx.update(
            checklist=checklist,
            can_change=lists.can_change(checklist, self.staff),
            items=list(checklist.items.order_by("position", "pk")),
            users=lists.used_by(checklist),
            addable=lists.ADDABLE_KINDS,
            update_source=checklist.source,
            error=kwargs.get("error", ""),
        )
        return ctx

    def _back(self):
        return redirect(self.edit_url(self.kwargs["pk"]))

    def locked_post(self, request, *args, **kwargs):
        checklist = self.checklist()
        self.require_change(checklist)
        try:
            if request.POST.get("action") == "update_from_library":
                update_from_library(checklist)
                message = f"Updated from {checklist.source.name} in the library."
            else:
                message = lists.apply_edit_action(checklist, request.POST)
        except KeyError:
            return HttpResponseBadRequest("Unknown action.")
        except (ValueError, TypeError) as exc:
            context = self.get_context_data(error=str(exc))
            return self.render_to_response(context, status=400)
        if message:
            messages.success(request, message)
        return self._back()


class ChecklistCopyView(_Base):
    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        original = self.checklist()
        copy = lists.create_checklist(
            self.tournament,
            name=lists.copy_name(self.tournament, original),
            sport="",
            copy_of=original,
        )
        messages.success(request, f"Made {copy.name}: same items, used by no league.")
        return redirect(self.list_url())


class ChecklistDeleteView(_Base):
    template_name = "inspection/checklist_delete.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        self.require_change(checklist)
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

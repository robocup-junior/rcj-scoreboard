"""Inspection checklists (W3-C2): the list, create (from a template, as a copy, blank), the item
editor, copy and delete. Recorded inspections are frozen against a checklist version, so editing
or deleting never changes a record (deleting only hides the checklist)."""

from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db.models import Count, Max
from django.http import Http404, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.template.defaultfilters import pluralize
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap
from soccer import inspection_checklists as lists
from soccer.models import (
    InspectionChecklist,
    InspectionChecklistItem,
    InspectionPoint,
    LeagueInspectionProfile,
)

KINDS = {"template": "From a template", "copy": "Copy of an existing checklist", "blank": "Blank"}
SUBLINES = {
    "template": "Start from a rulebook checklist",
    "copy": "Same items, new name",
    "blank": "Add every item yourself",
}


class _Base(TournamentLockedPostMixin, CapabilityRequiredMixin, TemplateView):
    required_caps = Cap.LEAGUE_CONFIGURE

    def list_url(self):
        return self.url("soccer:inspection_checklists")

    def checklist(self):
        return get_object_or_404(
            InspectionChecklist, pk=self.kwargs["pk"], tournament=self.tournament, archived=False
        )

    def require_change(self, checklist):
        if not lists.can_change(checklist, self.staff):
            raise PermissionDenied(
                "Changing this checklist requires permission to configure every league using it."
            )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["list_url"] = self.list_url()
        ctx["settings_url"] = reverse(
            "tournament:setup_inspection", kwargs={"slug": self.tournament.slug}
        )
        return ctx


class ChecklistListView(_Base):
    http_method_names = ["get", "head", "options"]
    template_name = "soccer/inspection/checklists.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = list(self.tournament.leagues.order_by("order", "name"))
        rows = list(
            InspectionChecklist.objects.filter(tournament=self.tournament, archived=False)
            .annotate(item_count=Count("items", distinct=True), latest=Max("versions__number"))
            .order_by("name")
        )
        own_types = [lg.league_type for lg in leagues]
        labels = dict(League.Type.choices)
        groups: dict[str, list] = {}
        for row in rows:
            row.users = lists.used_by(row)
            row.can_change = lists.can_change(row, self.staff)
            row.all_leagues = bool(leagues) and len(row.users) == len(leagues)
            row.assign_url = (
                reverse("tournament:setup_inspection", kwargs={"slug": self.tournament.slug})
                + f"?assign={row.pk}"
            )
            groups.setdefault(row.league_type, []).append(row)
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
        )
        return ctx


class ChecklistCreateView(_Base):
    template_name = "soccer/inspection/checklist_new.html"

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
            templates=[(v, lbl) for v, lbl in LeagueInspectionProfile.Category.choices],
            league_types=League.Type.choices,
            sources=InspectionChecklist.objects.filter(
                tournament=self.tournament, archived=False
            ).order_by("league_type", "name"),
            form=kwargs.get("form") or {},
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        data = request.POST
        try:
            copy_of = None
            if self.kind == "copy":
                copy_of = get_object_or_404(
                    InspectionChecklist,
                    pk=int(data.get("source") or 0),
                    tournament=self.tournament,
                    archived=False,
                )
            checklist = lists.create_checklist(
                self.tournament,
                name=data.get("name", ""),
                league_type=data.get("league_type", ""),
                template_key=data.get("template", "") if self.kind == "template" else "",
                copy_of=copy_of,
            )
        except (ValueError, TypeError) as exc:
            context = self.get_context_data(form=dict(data.items()), error=str(exc))
            return self.render_to_response(context, status=400)
        messages.success(
            request, f"Made {checklist.name}. Assign it to a point on the Inspection page."
        )
        return redirect(self.url("soccer:inspection_checklist_edit", pk=checklist.pk))


class ChecklistEditView(_Base):
    template_name = "soccer/inspection/checklist_edit.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        ctx.update(
            checklist=checklist,
            can_change=lists.can_change(checklist, self.staff),
            items=list(checklist.items.order_by("position", "pk")),
            users=lists.used_by(checklist),
            addable=lists.ADDABLE_KINDS,
            error=kwargs.get("error", ""),
        )
        return ctx

    def _back(self):
        return redirect(self.url("soccer:inspection_checklist_edit", pk=self.kwargs["pk"]))

    def locked_post(self, request, *args, **kwargs):
        checklist = self.checklist()
        self.require_change(checklist)
        post = request.POST
        action = post.get("action", "")
        try:
            if action == "rename":
                name = (
                    lists._free_name(self.tournament, post.get("name", ""))
                    if (post.get("name", "").strip().lower() != checklist.name.lower())
                    else post.get("name", "").strip()
                )
                checklist.name = name
                checklist.save(update_fields=["name"])
                messages.success(request, "Renamed.")
            elif action == "add_item":
                lists.add_item(
                    checklist,
                    label=post.get("label", ""),
                    kind=post.get("kind", ""),
                    unit=post.get("unit", ""),
                    limit=_number(post.get("limit")),
                    rule=post.get("rule", ""),
                )
                messages.success(request, "Item added.")
            elif action in ("update_item", "move_up", "move_down"):
                item = get_object_or_404(
                    InspectionChecklistItem, pk=int(post.get("item") or 0), checklist=checklist
                )
                if action == "update_item":
                    lists.update_item(
                        item,
                        label=post.get("label", ""),
                        rule=post.get("rule", ""),
                        unit=post.get("unit", ""),
                        limit=_number(post.get("limit")),
                        active=post.get("active") == "1",
                    )
                    messages.success(request, "Item saved.")
                else:
                    lists.move_item(item, -1 if action == "move_up" else 1)
            else:
                return HttpResponseBadRequest("Unknown action.")
        except (ValueError, TypeError) as exc:
            context = self.get_context_data(error=str(exc))
            return self.render_to_response(context, status=400)
        return self._back()


def _number(raw):
    raw = (raw or "").strip()
    if not raw:
        return None
    try:
        return float(Decimal(raw))
    except InvalidOperation:
        raise ValueError("A limit is a number.") from None


class ChecklistCopyView(_Base):
    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        original = self.checklist()
        copy = lists.create_checklist(
            self.tournament,
            name=lists.copy_name(self.tournament, original),
            league_type="",
            copy_of=original,
        )
        messages.success(request, f"Made {copy.name}: same items, used by no league.")
        return redirect(self.list_url())


class ChecklistDeleteView(_Base):
    template_name = "soccer/inspection/checklist_delete.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        checklist = self.checklist()
        self.require_change(checklist)
        point_rows = list(
            InspectionPoint.objects.filter(checklist=checklist, active=True).select_related(
                "league"
            )
        )
        from soccer.models import Inspection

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
            others=InspectionChecklist.objects.filter(tournament=self.tournament, archived=False)
            .exclude(pk=checklist.pk)
            .order_by("league_type", "name"),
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
                InspectionChecklist,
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

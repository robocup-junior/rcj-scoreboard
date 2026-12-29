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
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView

from core.ids import parse_pk
from core.mixins import TournamentLockedPostMixin
from core.roles import Cap
from core.web.library_copy import library_entries
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from inspection import checklists as lists
from inspection.checklists import copy_to_tournament, library_rows, update_from_library
from inspection.editor import ChecklistEditor
from inspection.hub import InspectionScopeMixin, InspectionTabMixin
from inspection.models import ChecklistTemplate, Inspection, InspectionPoint
from inspection.nav import CHECKLISTS_LIST, HUB_SPORTS
from inspection.points import PointError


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
                _(
                    "Changing this checklist requires permission to configure its sport and every "
                    "league using it."
                )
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
            raise PermissionDenied(_("You do not configure inspections for that sport."))
        return [self.sport]

    def listed_checklists(self):
        return self.tournament_checklists().filter(sport__in=self.sports())

    def library(self):
        return library_rows().filter(sport__in=self.sports())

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
        shown_checklists = list(
            shown.select_related("source")
            .annotate(item_count=Count("items", distinct=True), latest=Max("versions__number"))
            .order_by("sport", "name")
        )
        all_leagues_by_cid: dict[int, list] = {}
        active_abbrevs_by_cid: dict[int, list[str]] = {}
        if shown_checklists:
            for point in (
                InspectionPoint.objects.filter(checklist_id__in=[c.pk for c in shown_checklists])
                .select_related("league")
                .order_by("league__order", "league__name")
            ):
                all_leagues_by_cid.setdefault(point.checklist_id, []).append(point.league)
                if point.active:
                    abbrevs = active_abbrevs_by_cid.setdefault(point.checklist_id, [])
                    if point.league.abbrev not in abbrevs:
                        abbrevs.append(point.league.abbrev)
        rows = [
            {
                "checklist": checklist,
                "url": self.edit_url(checklist.pk),
                "can_change": lists.configures(self.staff, checklist.sport)
                and all(
                    Cap.LEAGUE_CONFIGURE in self.staff.caps(lg)
                    for lg in all_leagues_by_cid.get(checklist.pk, ())
                ),
                "item_count": checklist.item_count,
                "latest": checklist.latest,
                "users": active_abbrevs_by_cid.get(checklist.pk, []),
            }
            for checklist in shown_checklists
        ]
        all_items = list(everything)
        library_rows_ = library_entries(
            library,
            all_items,
            item_key="row",
            original_url_fn=lambda site: reverse("inspection:library_edit", kwargs={"pk": site.pk}),
            copy_url_fn=lambda copy: self.edit_url(copy.pk),
        )
        allowed = self.sports()
        sports = [(s.value, s.label) for s in HUB_SPORTS if s in allowed]
        if ctx.get("delete"):  # the red box goes under its checklist's row, else below the list
            box = ctx["delete"]
            box["in_rows"] = any(row["checklist"].pk == box["checklist"].pk for row in rows)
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
                total=len(all_items),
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
            return HttpResponseBadRequest(_("Unknown action."))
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
            raise PermissionDenied(_("You do not configure inspections for that sport."))
        try:
            checklist = lists.create_checklist(self.tournament, name=name, sport=sport)
        except (ValueError, TypeError) as exc:
            messages.error(request, str(exc))
            return redirect(self.list_url())
        messages.success(
            request,
            _("Made %(name)s. Assign it to a point on the Setup tab.") % {"name": checklist.name},
        )
        return redirect(self.edit_url(checklist.pk))

    def _copy_library(self, request):
        from core.web.library_copy import copy_library_item

        copy_library_item(
            request,
            library_qs=self.library(),
            pk_param="checklist",
            noun="checklist",
            copy_fn=lambda site: copy_to_tournament([site], self.tournament),
            already_copied=lambda site: self.tournament_checklists().filter(source=site).exists(),
        )
        return redirect(self.list_url())

    def _copy_checklist(self, request):
        original = self._own(request)
        # Opening another sport's checklist is fine; its copy is made in a sport the caller
        # configures, so they can edit, list and use it.
        allowed = self.sports()
        if not allowed:
            raise PermissionDenied(_("You do not configure inspections."))
        copy = lists.create_checklist(
            self.tournament,
            name=lists.copy_name(self.tournament, original),
            sport=original.sport if original.sport in allowed else allowed[0],
            copy_of=original,
        )
        messages.success(
            request, _("Made %(name)s: same items, used by no league.") % {"name": copy.name}
        )
        return redirect(self.list_url())

    def _update(self, request):
        checklist = self._own(request)
        self.require_change(checklist)
        if checklist.source_id is None:
            raise Http404
        update_from_library(checklist)
        messages.success(
            request, _("%(name)s now matches the library version.") % {"name": checklist.name}
        )
        return redirect(self.list_url())

    def _delete(self, request):
        """An unused checklist is deleted at once (the page asked in the shared dialog). One in
        use answers with the red box first: the leagues that use it switch to the checklist
        picked there ("replacement"), or to No inspections."""
        checklist = self._own(request)
        self.require_change(checklist)
        if not lists.used_by(checklist):
            lists.archive_checklist(checklist)
            messages.success(request, _("Deleted %(name)s.") % {"name": checklist.name})
            return redirect(self.list_url())
        raw = request.POST.get("replacement")
        if raw is None:
            return self._delete_box(checklist)
        replacement_id = None if raw == "none" else (parse_pk(raw) or 0)
        try:
            switched, replacement = lists.delete_in_use(checklist, replacement_id)
        except PointError as exc:
            return self._delete_box(checklist, error=str(exc))
        text = _("Deleted %(name)s.") % {"name": checklist.name}
        if replacement is None and switched:
            text += " " + ngettext(
                "%(count)s league now has No inspections.",
                "%(count)s leagues now have No inspections.",
                switched,
            ) % {"count": switched}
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
                ("none", _("No inspections")),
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
            users=lists.used_by(checklist),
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
                return HttpResponseBadRequest(_("This checklist is not a copy of a library one."))
            update_from_library(checklist)
            messages.success(
                request,
                _("Updated from %(name)s in the library.") % {"name": checklist.source.name},
            )
            return redirect(self.edit_url(checklist.pk))
        if not editor.is_valid():
            context = self.get_context_data(editor=editor)
            return self.render_to_response(context, status=400)
        editor.save()
        messages.success(request, _("Saved %(name)s.") % {"name": editor.name})
        return redirect(self.list_url())

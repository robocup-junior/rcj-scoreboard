"""The site library of judge screen templates (site admins, no tournament in the URL; spec D109).

A template is the starting point of a stage's judge screen: copied into a stage when the stage's
screen is first made, matched on league type, year and variant (:func:`rescue.rules.library.template_for`).
It links nothing: the links are made per stage, by block id. Shaped like the rule set library
(``rescue.rules.views``): a list with Library tools, an editor, Copy and Delete.
"""

from __future__ import annotations

import datetime

from django import forms
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count
from django.http import HttpResponseBadRequest, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.concurrency import ModelForm, Stale, check_token, token_for
from core.shorturl import SiteAdminRequiredMixin
from core.web.library_copy import LibraryCopyView, library_copy_name
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.widgets import PickGroup, PickList
from rescue.judge import (
    designer_state,
    flow_checks,
    flow_editor,
    flow_graph,
    screen,
)
from rescue.judge.designer_save import NAME_MAX, Refused
from rescue.judge.designer_views import json_body
from rescue.judge.models import RescueJudgeScreenTemplate
from rescue.judge.screen import without_links
from rescue.rules import library
from rescue.rules.views import LEAGUE_TYPES

SITE_LIST = "rescue_judge_templates_site"


def library_rows():
    return RescueJudgeScreenTemplate.objects.filter(tournament__isnull=True)


def name_problem(name: str, row=None) -> str | None:
    """Why ``name`` cannot be a library template's name, or None. A bundled template's name is its
    own (``load_bundled_templates`` matches by name and must never take an admin's row); an
    existing row keeps the name it has."""
    if not name:
        return "Give the template a name."
    if library_rows().exclude(pk=getattr(row, "pk", None)).filter(name__iexact=name).exists():
        return f"There is already a template called {name}."
    if name in library.bundled_template_names() and (row is None or row.name != name):
        return f"{name} is a bundled template's name. Choose another name."
    return None


class FactsForm(ModelForm):
    """What a template is matched on and called: the facts the designer's header card edits."""

    class Meta:
        model = RescueJudgeScreenTemplate
        fields = ("name", "league_type", "year", "variant", "notes")
        widgets = {"league_type": PickList(single=True, label="League")}

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        problem = name_problem(name, self.instance)
        if problem:
            raise forms.ValidationError(problem)
        return name


def facts_of(row, stage_count: int | None = None) -> dict:
    """The facts of ``row`` as the designer's header card holds them."""
    return {
        "name": row.name,
        "league_type": row.league_type,
        "year": row.year,
        "variant": row.variant,
        "notes": row.notes,
        "stage_count": row.screens.count() if stage_count is None else stage_count,
        "league_choices": [list(c) for c in LEAGUE_TYPES],
    }


def _score_actions(layout: dict, rules):
    """What the score actions of ``layout``'s flows are worth: the rules they compile to on the site's
    ``rules`` for the league (links made by block id, as a stage will), or, where that cannot be
    worked out, the flows that hold a score action, wiring and all: a template may change none."""
    from rescue.judge import flow_rules

    if rules is not None:
        targets = screen.Targets.of(rules.definition, rules.effective_layout())
        try:
            found = flow_rules.compile(screen.link(layout, targets), targets)
        except flow_rules.FlowError:
            found = None
        else:
            return [{k: v for k, v in r.items() if k != "id"} for r in found]
    return [
        (
            key,
            [{k: v for k, v in n.items() if k not in ("x", "y")} for n in flow["nodes"]],
            flow["links"],
        )
        for key, flow in layout["flows"].items()
        if any(flow_graph.is_score(n) for n in flow["nodes"])
    ]


def rules_for(row, facts: dict | None = None):
    """The site's default rule set for the league and variant of ``row`` (or of the ``facts`` being
    edited): what the designer draws the template on; None when the site has none for them."""
    facts = facts or {}
    return library.default_for(
        facts.get("league_type", row.league_type), facts.get("variant", row.variant)
    )


class LibraryView(SiteAdminRequiredMixin, TemplateView):
    """The site library: new template, load the bundled ones, open one to edit, copy, delete."""

    template_name = "rescue/judge_templates.html"

    def get(self, request, *args, **kwargs):
        if not library_rows().exists():
            library.load_bundled_templates()
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        types = dict(LEAGUE_TYPES)
        spec = FilterSpec(
            key=SITE_LIST,
            fields={"q": clean_text, "type": multi_cleaner(set(types))},
            multi=frozenset({"type"}),
        )
        state = resolve_filters(self.request, None, spec)
        everything = library_rows()
        shown = everything
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
        if "type" in state.values:
            shown = shown.filter(league_type__in=state.values["type"])
        rows = list(shown.annotate(stage_count=Count("screens")))
        return super().get_context_data(
            **kwargs,
            rows=[
                {"row": r, "url": reverse("rescue_judge_templates:library_edit", args=[r.pk])}
                for r in rows
            ],
            newer_bundled=library.newer_bundled_templates(),
            new_for_choices=LEAGUE_TYPES,
            new_for="line",
            type_choices=LEAGUE_TYPES,
            selected_types=state.values.get("type", []),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="template",
                choices=(("type", "League", types),),
            ),
        )

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "create":
            return self.create(request)
        if action == "load":
            written = library.load_bundled_templates()
            messages.success(request, f"Loaded the bundled templates ({written} added or updated).")
        elif action == "delete":
            row = get_object_or_404(library_rows(), pk=_posted_pk(request))
            stages = delete_row(row)
            messages.success(
                request,
                f"Deleted {row.name}."
                + (
                    f" {stages} stage{' keeps its' if stages == 1 else 's keep their'} judge screen."
                    if stages
                    else ""
                ),
            )
        else:
            return HttpResponseBadRequest("Unknown action.")
        return redirect("rescue_judge_templates:library")

    def create(self, request):
        name = " ".join((request.POST.get("name") or "").split())[:NAME_MAX]
        league_type = request.POST.get("league_type")
        problem = name_problem(name) or (
            None if league_type in dict(LEAGUE_TYPES) else "Choose a league for the template."
        )
        if problem:
            messages.error(request, problem)
            return redirect("rescue_judge_templates:library")
        layout = screen.empty()
        row = RescueJudgeScreenTemplate.objects.create(
            name=name,
            league_type=league_type,
            year=datetime.date.today().year,
            layout=layout,
            source_hash=screen.layout_hash(layout),
        )
        messages.success(request, f"Created the template {row.name}.")
        return redirect("rescue_judge_templates:library_edit", pk=row.pk)


@transaction.atomic
def delete_row(row: RescueJudgeScreenTemplate) -> int:
    """Delete a library template. The stages that copied it keep their screens and lose only the
    link (no more "Update available"), saved one by one so the change is logged. Returns how many
    stages were unlinked."""
    screens = list(row.screens.all())
    for stage_screen in screens:
        stage_screen.template = None
        stage_screen.save(update_fields=["template", "updated_at"])
    row.delete()
    return len(screens)


def _posted_pk(request) -> int:
    """The posted ``template`` id; 0 (no such row, so a 404) for anything that is not a number."""
    value = request.POST.get("template", "")
    return int(value) if value.isascii() and value.isdigit() else 0


class LibraryEditView(SiteAdminRequiredMixin, TemplateView):
    """A template in the judge screen designer (``templates/rescue/judge/designer.html``), library
    mode: the stage designer's page and script without a stage, with the facts of the template in
    its header card. ``design`` is the one JSON the script starts from (``#jd-data``)."""

    template_name = "rescue/judge/designer.html"

    def get_context_data(self, **kwargs):
        row = get_object_or_404(library_rows(), pk=self.kwargs["pk"])
        rules = rules_for(row)
        entry = row.variant == "entry"
        design = None
        if rules is not None:
            design = {
                "mode": "library",
                **designer_state.library_state(
                    rules, row.league_type, entry, screen.read(row.layout, league=row.league_type)
                ),
                "facts": facts_of(row),
                "tokens": {"template": token_for(row)},
                "kept": [],
                "shared": 0,  # no stage is re-scored by a template
                "readonly": False,
                "csrf": get_token(self.request),
                "stage_name": row.name,
                "rule_set_name": rules.name,
                "flow_palette": flow_graph.palette(row.league_type),
                "urls": {
                    "data": reverse("rescue_judge_templates:library_edit_data", args=[row.pk]),
                    "flow_graph": reverse(
                        "rescue_judge_templates:library_edit_data", args=[row.pk]
                    ),
                    "list": reverse("rescue_judge_templates:library"),
                },
            }
        return super().get_context_data(
            **kwargs,
            mode="library",
            base_template="documents/_site_frame.html",
            template=row,
            object=row,
            rule_set=rules,
            design=design,
            template_choices=[
                (PickGroup("Template"), [(row.pk, row.name), ("copy", "Save as a copy…")])
            ],
            template_value=str(row.pk),
            list_url=reverse("rescue_judge_templates:library"),
        )


class LibraryDataView(SiteAdminRequiredMixin, View):
    """The library designer's JSON: ``{"action": "preview" | "save", "layout", "facts"?}``. Links
    in the layout are cleared (a template links nothing); ``cleared`` says how many there were."""

    http_method_names = ["post", "options"]

    def post(self, request, pk):
        row = get_object_or_404(library_rows(), pk=pk)
        if (
            request.content_type == "application/x-www-form-urlencoded"
        ):  # the Flow tab's graph editor
            return flow_editor.handle(
                request.POST, lambda posted: self.state_of(row, posted), library=True
            )
        payload = json_body(request)
        if payload is None:
            return JsonResponse({"error": "That request could not be read."}, status=400)
        try:
            action = payload.get("action")
            if action not in ("preview", "save", "copy"):
                raise Refused("That request could not be read.")
            layout, cleared, form = self.read(row, payload)
            if action == "save":
                return self.save(row, form, layout, cleared, payload.get("tokens"))
            if action == "copy":
                return self.copy(row, payload, form, layout)
            return JsonResponse({**self.state(form, layout), "cleared": cleared})
        except Refused as refused:
            return JsonResponse({"error": refused.message}, status=refused.status)

    def read(self, row, payload: dict):
        """``(layout without links, how many links it had, facts form)`` of a posted draft; Refused when it cannot be read."""
        form = self.facts_form(
            row, payload.get("facts")
        )  # its league type is the draft's, not the stored row's
        try:
            layout, cleared = without_links(
                screen.read(payload.get("layout"), league=form.cleaned_data["league_type"])
            )
        except screen.ScreenFormatError as error:
            raise Refused(str(error)) from error
        return layout, cleared, form

    def state(self, form, layout: dict) -> dict:
        rules = rules_for(form.instance, form.data)
        if rules is None:
            raise Refused("The site has no scoring rules for that league yet.")
        return designer_state.library_state(
            rules, form.data["league_type"], form.data["variant"] == "entry", layout
        )

    def state_of(self, row, payload: dict) -> dict:
        """The designer's state of a posted draft; empty when it is refused (the designer says why itself)."""
        try:
            layout, _, form = self.read(row, payload)
            return self.state(form, layout)
        except Refused:
            return {}

    @staticmethod
    def facts_form(row, posted) -> FactsForm:
        """A :class:`FactsForm` of the posted facts over what ``row`` has; Refused when invalid."""
        if posted is not None and not isinstance(posted, dict):
            raise Refused("The facts of the template are malformed.")
        data = {
            k: v
            for k, v in {**facts_of(row, 0), **(posted or {})}.items()
            if k in FactsForm.Meta.fields
        }
        if not all(v is None or isinstance(v, (str, int)) for v in data.values()):
            raise Refused("The facts of the template are malformed.")
        form = FactsForm({k: "" if v is None else v for k, v in data.items()}, instance=row)
        if not form.is_valid():
            raise Refused(next(iter(form.errors.values()))[0])
        return form

    @staticmethod
    def refuse_unfit(row, form, layout: dict, doing: str) -> None:
        """Refuse ``layout`` while it has a Must fix or changes the score actions ``row`` holds."""
        league = form.cleaned_data["league_type"]
        must = designer_state.label_checks(layout) + flow_checks.flow_checks(
            layout, league=league, linked=False
        )
        if problem := next((c for c in must if c["level"] == "must"), None):
            raise Refused(problem["text"] + f" Fix it before {doing}.")
        if _score_actions(layout, rules_for(row, form.data)) != _score_actions(
            screen.read(row.layout), rules_for(row, form.data)
        ):
            raise Refused(
                "Score actions belong to a rule set. Edit them on a stage, not in the library."
            )

    def copy(self, row, payload: dict, form, layout: dict):
        """A new library row with the posted name, the facts and the draft's layout; the edited row
        stays as it was saved."""
        name = " ".join(str(payload.get("name") or "").split())[:NAME_MAX]
        if problem := name_problem(name):
            raise Refused(problem)
        self.refuse_unfit(row, form, layout, "saving a copy")
        try:
            with (
                transaction.atomic()
            ):  # a second copy under the same name at the same moment loses here
                made = RescueJudgeScreenTemplate.objects.create(
                    name=name,
                    league_type=form.cleaned_data["league_type"],
                    year=form.cleaned_data["year"],
                    variant=form.cleaned_data["variant"],
                    notes=form.cleaned_data["notes"],
                    layout=layout,
                    source_hash=screen.layout_hash(layout),
                )
        except IntegrityError:
            raise Refused(f"There is already a template called {name}.") from None
        return JsonResponse(
            {"ok": True, "url": reverse("rescue_judge_templates:library_edit", args=[made.pk])}
        )

    def save(self, row, form, layout: dict, cleared: int, tokens):
        self.refuse_unfit(row, form, layout, "saving")
        with transaction.atomic():
            current = get_object_or_404(library_rows().select_for_update(), pk=row.pk)
            try:
                check_token(current, tokens.get("template") if isinstance(tokens, dict) else None)
            except Stale as stale:
                raise Refused(str(stale), 409) from stale
            row = form.save(commit=False)
            row.layout, row.source_hash = layout, screen.layout_hash(layout)
            row.save()
        return JsonResponse(
            {
                "ok": True,
                "saved_at": timezone.localtime().strftime("%H:%M %Z"),
                "tokens": {"template": token_for(row)},
                "scores_changed": False,
                "rescore": [],
                "cleared": cleared,
                "facts": facts_of(row),
            }
        )


class LibraryCopyTemplateView(LibraryCopyView):
    edit_route = "rescue_judge_templates:library_edit"

    def rows(self):
        return library_rows()

    def copy(self, row):
        """A new library row "Copy of <name>" with ``row``'s facts and layout: a name no bundled
        template has, so loading the bundled templates never takes it."""
        taken = [*library_rows().values_list("name", flat=True), *library.bundled_template_names()]
        return RescueJudgeScreenTemplate.objects.create(
            name=library_copy_name(taken, row.name, NAME_MAX),
            league_type=row.league_type,
            year=row.year,
            variant=row.variant,
            notes=row.notes,
            layout=row.layout,
            source_hash=row.source_hash,
        )

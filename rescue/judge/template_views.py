"""The site library of judge screen templates (site admins, no tournament in the URL; spec D109).

A template is the starting point of a stage's judge screen: copied into a stage when the stage's
screen is first made, matched on league type, year and variant (:func:`rescue.rules.library.template_for`).
It links nothing: the links are made per stage, by block id. Shaped like the rule set library
(``rescue.rules.views``): a list with Library tools, an editor, Copy and Delete.
"""

from __future__ import annotations

import datetime
import json

from django import forms
from django.contrib import messages
from django.db import transaction
from django.db.models import Count
from django.http import HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView, UpdateView

from core.shorturl import SiteAdminRequiredMixin
from core.web.crud import FailedSaveStatusMixin
from core.web.library_copy import LibraryCopyView, library_copy_name
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from rescue.judge import screen
from rescue.judge.models import RescueJudgeScreenTemplate
from rescue.rules import library
from rescue.rules.models import RescueRuleSet

SITE_LIST = "rescue_judge_templates_site"
LEAGUE_TYPES = list(RescueRuleSet.League.choices)
NAME_MAX = RescueJudgeScreenTemplate._meta.get_field("name").max_length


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


def without_links(layout: dict) -> tuple[dict, int]:
    """``layout`` with every block's and chip's link emptied (a template links nothing: a stage
    makes the links when it copies the template) and nothing marked as added in a stage, and how
    many links were there."""
    out = {
        **layout,
        "chips": [dict(c) for c in layout["chips"]],
        "blocks": [dict(b) for b in layout["blocks"]],
        "groups": [dict(g) for g in layout["groups"]],
    }
    cleared = 0
    for item in (*out["chips"], *out["blocks"]):
        cleared += item["link"] is not None
        item["link"] = None
    for item in (*out["blocks"], *out["groups"]):
        item.pop("origin", None)
    return out, cleared


class TemplateForm(forms.ModelForm):
    layout_json = forms.CharField(
        label="Layout",
        widget=forms.Textarea(
            attrs={"rows": 26, "class": "font-monospace", "spellcheck": "false", "wrap": "off"}
        ),
        help_text=(
            "The judge screen as JSON: its blocks, groups, map chips and the arrangement of each page "
            "per device. A template links nothing; any link in it is cleared when you save."
        ),
    )

    class Meta:
        model = RescueJudgeScreenTemplate
        fields = ("name", "league_type", "year", "variant", "notes")
        labels = {"variant": "Variant"}
        help_texts = {
            "year": "A stage's screen is copied from the template with its rule set's league, year and variant.",
            "variant": "Leave empty for the main competition; Line Entry is “entry”.",
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.cleared = 0
        self.layout = None
        if self.instance.pk and not self.is_bound:
            self.initial["layout_json"] = json.dumps(
                self.instance.layout, indent=2, ensure_ascii=False
            )

    def clean_name(self):
        name = " ".join(self.cleaned_data["name"].split())
        problem = name_problem(name, self.instance)
        if problem:
            raise forms.ValidationError(problem)
        return name

    def clean_layout_json(self):
        try:
            data = json.loads(self.cleaned_data["layout_json"])
        except json.JSONDecodeError as error:
            raise forms.ValidationError(
                f"This is not valid JSON (line {error.lineno}, column {error.colno}): {error.msg}."
            ) from None
        try:
            layout = screen.read(data)
        except screen.ScreenFormatError as error:
            raise forms.ValidationError(str(error)) from None
        self.layout, self.cleared = without_links(layout)
        return self.cleaned_data["layout_json"]

    def save(self, commit=True):
        row = super().save(commit=False)
        row.layout, row.source_hash = self.layout, screen.layout_hash(self.layout)
        if commit:
            row.save()
        return row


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


class LibraryEditView(SiteAdminRequiredMixin, FailedSaveStatusMixin, UpdateView):
    template_name = "rescue/judge_template_edit.html"
    form_class = TemplateForm

    def get_object(self, queryset=None):
        return get_object_or_404(
            library_rows().annotate(stage_count=Count("screens")), pk=self.kwargs["pk"]
        )

    def get_context_data(self, **kwargs):
        return super().get_context_data(**kwargs, list_url=self.get_success_url())

    def get_success_url(self):
        return reverse("rescue_judge_templates:library")

    def form_valid(self, form):
        row = form.save()
        messages.success(
            self.request,
            f"Saved {row.name}."
            + (
                f" Cleared {form.cleared} link{'s' if form.cleared != 1 else ''}: a template links nothing."
                if form.cleared
                else ""
            ),
        )
        return redirect(self.get_success_url())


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

"""The interview editor, and the Templates tab with its template editor.

Both editors are one page with two tabs, General (name, description, settings) and Rubric (the
documents rubric builder), saved together (``documents.tabs.save_editor``). A template is a
starting point: editing it never changes an interview made from it, and a tournament copy
changes only with "Update from library"."""

from copy import deepcopy

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.functional import cached_property
from django.views import View
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.ids import parse_pk
from core.web.nav import append_next, safe_next_url
from core.web.ui import tab_list
from documents.rubric import PostedRubric, points_line
from documents.scoring import payload_max_points
from documents.tabs import TOURNAMENT_BASE, editor_tab, save_editor
from interviews.forms import InterviewForm, TemplateForm, audience_choices, name_taken
from interviews.hub import (
    InterviewsScopeMixin,
    InterviewsTabMixin,
    LeagueFilterMixin,
    templates_for,
)
from interviews.models import InterviewTemplate
from interviews.nav import TEMPLATES_LIST
from interviews.rubric import sync_interview_rubric
from interviews.templates_lib import (
    copy_to_tournament,
    new_interview,
    rubric_payload,
    update_from_library,
)


class EditorMixin:
    """GET and save of the editor page (``interviews/editor.html``). A view says what it edits
    (``target``), its form, its saved rubric and how a posted one is stored, and where Save and
    Cancel go (``list_url``, unless the page was opened with ``?next=``)."""

    template_name = "interviews/editor.html"
    base_template = TOURNAMENT_BASE
    kind = "template"  # "interview" or "template"

    def target(self):
        raise NotImplementedError

    def make_form(self, obj, data=None):
        raise NotImplementedError

    def saved_rubric(self, obj) -> list:
        return obj.rubric

    def store_rubric(self, saved, payload) -> None:
        saved.rubric = payload
        saved.save(update_fields=["rubric"])

    def list_url(self) -> str:
        raise NotImplementedError

    def return_url(self) -> str:
        return safe_next_url(self.request) or self.list_url()

    def editor_context(self, obj, form, rubric=None) -> dict:
        rubric = rubric or PostedRubric({})
        seed = self.saved_rubric(obj)
        tab = editor_tab(self.request.GET.get("tab"), form=form, rubric_errors=rubric.errors)
        # The page's own query (the add page's league, template and name) stays on both tabs.
        query = self.request.GET.copy()
        query.pop("tab", None)
        here = self.request.path + (f"?{query.urlencode()}&" if query else "?")
        return {
            "base_template": self.base_template,
            "obj": obj,
            "kind": self.kind,
            "form": form,
            "tab": tab,
            "editor_tabs": tab_list(
                tab, [("general", "General", here[:-1]), ("rubric", "Rubric", here + "tab=rubric")]
            ),
            "next_url": safe_next_url(self.request),
            "cancel_url": self.return_url(),
            "graph_open_url": self.url("documents:scoring_graph_open", kind="interview", pk=obj.pk)
            if self.kind == "interview" and obj.pk
            else "",
            **rubric.context(seed, points_line(payload_max_points(seed))),
        }

    def get(self, request, *args, **kwargs):
        obj = self.target()
        return self.render_to_response(
            self.get_context_data(**self.editor_context(obj, self.make_form(obj)))
        )

    def after_form(self, saved) -> None:
        """Runs once the settings are saved, before a posted rubric is stored."""

    def save(self, request):
        obj = self.target()
        form = self.make_form(obj, request.POST)
        rubric = PostedRubric(request.POST)
        if save_editor(form, rubric, self.store_rubric, after_form=self.after_form):
            messages.success(request, f"Saved {form.instance.name}.")
            return redirect(self.return_url())
        context = self.get_context_data(**self.editor_context(obj, form, rubric))
        return self.render_to_response(context, status=400)


class InterviewEditView(TournamentLockedPostMixin, EditorMixin, InterviewsScopeMixin, TemplateView):
    """The editor of a league's interview. Scores of a removed rubric question stay stored but
    no longer count."""

    kind = "interview"

    def target(self):
        return self.interview(self.kwargs["pk"])

    def make_form(self, obj, data=None):
        return InterviewForm(data, instance=obj)

    def saved_rubric(self, obj):
        return rubric_payload(obj)

    def store_rubric(self, saved, payload):
        sync_interview_rubric(saved, payload)

    def list_url(self):
        return self.url("interviews:hub")

    def locked_post(self, request, *args, **kwargs):
        return self.save(request)


class InterviewAddView(InterviewEditView):
    """ "Add interview" on a league's card: the editor of a new interview of ``?league=``, empty
    and named ``?name=``, or a copy of ``?template=`` (named after it unless named). Nothing is
    stored until Save; Cancel leaves nothing behind."""

    @cached_property
    def choice(self):
        """``(league, template or None)`` from the query: a league the caller configures and a
        template it offers (else 404). A Save whose template was deleted meanwhile gets None and
        ``template_gone``, for a form error instead of a 404."""
        get = self.request.GET
        league = next(
            (
                lg
                for lg in self.leagues(all_sports=True)
                if lg.pk == parse_pk(get.get("league", ""))
            ),
            None,
        )
        if league is None:
            raise Http404
        raw = get.get("template") or ""
        template = templates_for(league).filter(pk=parse_pk(raw) or 0).first() if raw else None
        if raw and template is None:
            if self.request.method != "POST":
                raise Http404  # a template that is not on offer
            self.template_gone = True
        return league, template

    template_gone = False

    def make_form(self, obj, data=None):
        form = super().make_form(obj, data)
        if data is not None and self.template_gone:
            form.is_valid()
            form.add_error(None, "The template was deleted; choose another or start empty.")
        return form

    def editor_context(self, obj, form, rubric=None) -> dict:
        context = super().editor_context(obj, form, rubric)
        if self.template_gone:  # Save again starts empty, keeping what was typed
            query = self.request.GET.copy()
            query.pop("template")
            context["form_action"] = f"{self.request.path}?{query.urlencode()}"
        return context

    def chosen_name(self) -> str:
        return " ".join((self.request.GET.get("name") or "").split())

    def target(self):
        league, template = self.choice
        return new_interview(league, template, self.chosen_name())

    def saved_rubric(self, obj):
        return deepcopy(obj.template.rubric) if obj.template else []

    def after_form(self, saved):
        # The template's rubric even when the page posted none (without the builder's script).
        if saved.template and saved.template.rubric:
            sync_interview_rubric(saved, deepcopy(saved.template.rubric))

    def list_url(self):
        return self.url("interviews:hub") + f"#league-{self.choice[0].pk}"

    def get(self, request, *args, **kwargs):
        if "league" not in request.GET:  # opened without the hub's chooser
            return redirect(self.url("interviews:hub"))
        league, template = self.choice
        name = self.chosen_name()
        if template is None and not name:
            messages.error(request, "Give the new interview a name.")
            return redirect(self.list_url())
        if name and name_taken(league, name):
            messages.error(request, f"{league.abbrev} already has an interview called {name}.")
            return redirect(self.list_url())
        return super().get(request, *args, **kwargs)


class _TournamentTemplates:
    """The tournament's templates the caller may see and edit: hosts every one, a committee
    those of its sports (everyone's are the hosts', as for document templates)."""

    def form_sports(self):
        return None if self.staff.everything else set(self.configured_sports())

    def _for_caller(self, qs):
        sports = self.form_sports()
        return qs if sports is None else qs.filter(audience__in=sports)

    def own_templates(self):
        return self._for_caller(InterviewTemplate.objects.filter(tournament=self.tournament))

    def library(self):
        return self._for_caller(InterviewTemplate.objects.filter(tournament__isnull=True))

    def template(self, pk):
        found = self.own_templates().filter(pk=pk).first()
        if found is None:
            raise Http404
        return found

    def list_url(self):
        return self.url("interviews:templates")


class TemplatesView(
    _TournamentTemplates,
    LeagueFilterMixin,
    TournamentLockedPostMixin,
    InterviewsTabMixin,
    TemplateView,
):
    """The Templates tab: the tournament's templates, and the site library to copy from."""

    template_name = "interviews/templates.html"
    active_tab = "templates"
    list_key = TEMPLATES_LIST
    noun = "template"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues, shown_leagues, spec, state = self.filtered()
        everything, library = self.own_templates(), self.library()
        copies = {t.source_id: t for t in everything if t.source_id}
        if self.sport:
            everything = everything.filter(audience__in=["", self.sport])
            library = library.filter(audience__in=["", self.sport])
        shown = everything
        if "league" in state.values:
            # The templates offered to the chosen leagues: everyone's and their sports'.
            offered = ["", *{lg.league_type for lg in shown_leagues}]
            shown, library = (
                shown.filter(audience__in=offered),
                library.filter(audience__in=offered),
            )
        rows = [
            {
                "template": t,
                "url": append_next(
                    self.url("interviews:template_edit", pk=t.pk), self.request.get_full_path()
                ),
                "points": points_line(payload_max_points(t.rubric)),
                "in_use": t.in_use,
            }
            for t in shown.select_related("source").annotate(in_use=Count("interviews"))
        ]
        offered = audience_choices(self.form_sports())
        values = [value for value, _ in offered]
        ctx.update(
            rows=rows,
            library=[
                {
                    "template": site,
                    "copy": copies.get(site.pk),
                    "original_url": reverse("interviews:library_edit", kwargs={"pk": site.pk}),
                }
                for site in library
            ],
            new_url=self.url("interviews:template_new"),
            new_for_choices=offered,
            new_for=self.sport if self.sport in values else values[0],
            is_site_admin=self.request.user.is_superuser,
            **self.filter_context(leagues, spec, state, shown=len(rows), total=everything.count()),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        if request.POST.get("action") != "copy":
            raise Http404
        site = self.library().filter(pk=parse_pk(request.POST.get("template", "")) or 0).first()
        if site is None:
            messages.error(request, "That template is not in the library.")
        elif copy_to_tournament(self.tournament, [site]):
            messages.success(request, f"Copied {site.name} to this tournament.")
        else:
            messages.info(request, f"{site.name} is already copied to this tournament.")
        return redirect(self.list_url())


class TemplateNewView(_TournamentTemplates, TournamentLockedPostMixin, InterviewsScopeMixin, View):
    """ "New template": an empty template for the chosen "For" (the caller's first choice
    when it is not one of them), opened in its editor."""

    def locked_post(self, request, *args, **kwargs):
        name = " ".join((request.POST.get("name") or "").split())
        if not name:
            messages.error(request, "Give the new template a name.")
            return redirect(self.list_url())
        offered = [value for value, _ in audience_choices(self.form_sports())]
        posted = request.POST.get("audience")
        audience = posted if posted in offered else offered[0]
        template = InterviewTemplate.objects.create(
            tournament=self.tournament, name=name[:120], audience=audience
        )
        messages.success(request, f"Created the template {template.name}.")
        return redirect(self.url("interviews:template_edit", pk=template.pk))


class TemplateEditView(
    _TournamentTemplates, TournamentLockedPostMixin, EditorMixin, InterviewsScopeMixin, TemplateView
):
    """A tournament template's editor, with "Update from library" for a copy."""

    def target(self):
        return self.template(self.kwargs["pk"])

    def make_form(self, obj, data=None):
        return TemplateForm(data, instance=obj, audiences=audience_choices(self.form_sports()))

    def locked_post(self, request, *args, **kwargs):
        if request.POST.get("action") != "update_from_library":
            return self.save(request)
        template = self.target()
        if template.source_id is None:
            raise Http404
        update_from_library(template)
        messages.success(request, f"{template.name} now matches the library version.")
        return redirect(append_next(request.path + self.sport_query(), safe_next_url(request)))


class TemplateDeleteView(
    _TournamentTemplates, TournamentLockedPostMixin, InterviewsScopeMixin, View
):
    """Delete a tournament template. Interviews made from it keep their copy."""

    def locked_post(self, request, *args, **kwargs):
        template = self.template(self.kwargs["pk"])
        template.delete()
        messages.success(request, f"Deleted {template.name}.")
        return redirect(self.list_url())

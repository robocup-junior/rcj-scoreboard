"""Pages of the rule sets: the tournament's Rule sets tab, the site library, the editor, and a
stage's rules (choose another rule set, re-score).

Library and copies share one list template and one editor, as in the other template libraries
(docs/DESIGN.md, "Template library tab")."""

from __future__ import annotations

import datetime
import json
from urllib.parse import quote

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.mixins import CapabilityRequiredMixin, StageScopedMixin
from core.roles import Cap
from core.shorturl import SiteAdminRequiredMixin
from core.web.nav import append_next, safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.ui import tab_list
from rescue.models import RescueRun
from rescue.rules import editor, editor_page, library, preview, rescore
from rescue.rules.library import library_rows
from rescue.rules.models import RescueRuleSet, RescueStageRules
from rescue.rules.schema import empty_definition
from rescue.rules.service import NoRuleSet, rule_set_for, wanted_variant
from rescue.views.guards import _require_rescue_stage, _require_run_stage

RULE_SETS_LIST = "rescue_rule_sets"
SITE_RULE_SETS_LIST = "rescue_rule_sets_site"
LEAGUE_TYPES = [(value, label) for value, label in RescueRuleSet.League.choices]


class RuleSetListMixin:
    """The list of the Rule sets tab (this tournament's copies and the library, shaped like the
    Checklists tab) and of the site library page (``tournament_scope`` None)."""

    template_name = "rescue/rule_sets.html"
    tournament_scope = None
    carry = ()
    fixed: dict = {}  # tournament lists only: league_type, variant and kind the page is for

    def used_by(self, rows):
        """``{rule set pk: [{"name", "url", "here"}]}``: the stages that score with each of
        ``rows``, each linked to its Rules page (``here``: the page's own stage)."""
        links = RescueStageRules.objects.filter(rule_set__in=rows).select_related("stage__league")
        used: dict[int, list[dict]] = {}
        for link in links:
            stage = link.stage
            url = reverse(
                "rescue:stage_rules",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            )
            here = getattr(self, "stage", None)
            used.setdefault(link.rule_set_id, []).append(
                {
                    "name": f"{stage.league.abbrev} · {stage.name}",
                    "url": url,
                    "here": here is not None and here.pk == stage.pk,
                }
            )
        return used

    def library_edit_url(self, row):
        return reverse("rescue_rules:library_edit", kwargs={"pk": row.pk})

    def tournament_context(self):
        """This tournament's rule sets and the library, narrowed to ``self.fixed``: the league
        type, variant and kind of the stage the page is for."""
        tournament = self.tournament_scope
        spec = FilterSpec(key=RULE_SETS_LIST, fields={"q": clean_text}, carry=self.carry)
        state = resolve_filters(self.request, tournament, spec)
        everything = RescueRuleSet.objects.filter(
            tournament=tournament, archived=False, **self.fixed
        )
        shown, library = everything, library_rows().filter(**self.fixed)
        if "q" in state.values:
            shown = shown.filter(name__icontains=state.values["q"])
            library = library.filter(name__icontains=state.values["q"])
        copies = {r.source_id: r for r in everything if r.source_id}
        rows = list(shown.select_related("source"))
        used = self.used_by(rows)
        here = self.request.get_full_path()
        return {
            "rows": [
                {
                    "rule_set": r,
                    "url": append_next(self.edit_url(r), here),
                    "users": used.get(r.pk, []),
                }
                for r in rows
            ],
            "library": [
                {
                    "rule_set": r,
                    "copy": copies.get(r.pk),
                    "copy_url": append_next(self.edit_url(copies[r.pk]), here)
                    if r.pk in copies
                    else "",
                    "original_url": self.library_edit_url(r),
                }
                for r in library
            ],
            **filter_bar_context(
                spec, state, shown=len(rows), total=everything.count(), noun="rule set"
            ),
        }

    def site_context(self):
        types = dict(LEAGUE_TYPES)
        spec = FilterSpec(
            key=SITE_RULE_SETS_LIST,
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
        rows = list(shown.annotate(copy_count=Count("copies", distinct=True)))
        return {
            "site_rows": [{"rule_set": r, "url": self.library_edit_url(r)} for r in rows],
            "type_choices": LEAGUE_TYPES,
            "selected_types": state.values.get("type", []),
            **filter_bar_context(
                spec,
                state,
                shown=len(rows),
                total=everything.count(),
                noun="rule set",
                choices=(("type", "League", types),),
            ),
        }

    def list_context(self):
        base = {"scope": self.tournament_scope, "new_for_choices": LEAGUE_TYPES, "new_for": "line"}
        if self.fixed:
            base["fixed_label"] = RescueRuleSet.League(self.fixed["league_type"]).label
        if self.tournament_scope is None:
            return {**base, **self.site_context()}
        return {**base, **self.tournament_context(), "archived": self.tournament_scope.is_archived}

    def apply_action(self, request, back):
        """A posted action of the tournament's rule set list (create, copy_library, copy, update,
        delete); ``back`` is the response that shows the list again."""
        action = request.POST.get("action", "create")
        pk = request.POST.get("rule_set")
        if action == "create":
            self.create_rule_set(request, self.tournament)
            return back
        if action == "copy_library":
            site = get_object_or_404(library_rows().filter(**self.fixed), pk=pk)
            copy = library.copy_to_tournament([site], self.tournament)[0]
            messages.success(request, f"Copied {site.name} as {copy.name}.")
            return back
        row = get_object_or_404(RescueRuleSet, pk=pk, tournament=self.tournament, archived=False)
        if action == "copy":
            copy = library.copy_one(row, self.tournament, link=False)
            copy.source = row.source
            copy.save(update_fields=["source"])
            messages.success(request, f"Copied as {copy.name}.")
        elif action == "update":
            if row.source is None:
                raise Http404
            library.update_from_library(row)
            messages.success(
                request, f"{row.name} now has the library's rules. Nothing was re-scored."
            )
        elif action == "delete":
            if library.used_by(row):
                messages.error(request, f"{row.name} is used by a stage and cannot be deleted.")
            elif RescueRun.objects.filter(rule_version__rule_set=row).exists():
                messages.error(
                    request,
                    f"{row.name} scored runs, so it cannot be deleted. Those runs keep the rules "
                    "they were scored with.",
                )
            else:
                row.delete()
                messages.success(request, "Rule set deleted.")
        else:
            raise Http404
        return back

    def create_rule_set(self, request, tournament):
        name = " ".join((request.POST.get("name") or "").split())[:120]
        league_type = self.fixed.get("league_type") or request.POST.get("league_type")
        if not name or league_type not in dict(LEAGUE_TYPES):
            messages.error(request, "Give the new rule set a name and a league.")
            return None
        taken = RescueRuleSet.objects.filter(tournament=tournament, name=name, archived=False)
        if taken.exists():
            messages.error(request, f"There is already a rule set called {name}.")
            return None
        row = RescueRuleSet.objects.create(
            tournament=tournament,
            name=name,
            league_type=league_type,
            variant=self.fixed.get("variant", ""),
            kind=self.fixed.get("kind", RescueRuleSet.Kind.STANDARD),
            year=datetime.date.today().year,
            definition=empty_definition(),
        )
        messages.success(request, f"Created the rule set {row.name}.")
        return row


class LibraryView(SiteAdminRequiredMixin, RuleSetListMixin, TemplateView):
    """The site library: new rule set, load the bundled ones, open one to edit."""

    def edit_url(self, row):
        return self.library_edit_url(row)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            self.list_context(), is_site_admin=True, base_template="documents/_site_frame.html"
        )
        return ctx

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "create":
            row = self.create_rule_set(request, None)
            if row is not None:
                return redirect("rescue_rules:library_edit", pk=row.pk)
        elif action == "load":
            written = library.load_bundled()
            messages.success(request, f"Loaded the bundled rule sets ({written} added or updated).")
        else:
            raise Http404
        return redirect("rescue_rules:library")


class EditorMixin:
    """One rule set in one page: tabs of cards, one form, one Save. Add, Remove and the arrows
    change the draft the page shows; nothing reaches the stored rules until Save."""

    template_name = "rescue/rule_set_editor.html"
    can_try = False

    def rule_set(self) -> RescueRuleSet:
        raise NotImplementedError

    def list_url(self) -> str:
        raise NotImplementedError

    def back_url(self) -> str:
        """Where Cancel goes: the page the editor was opened from (``?next=``), else the list."""
        return safe_next_url(self.request) or self.list_url()

    def page(
        self,
        rule_set,
        *,
        draft=None,
        data=None,
        errors=None,
        page_errors=(),
        focus=None,
        tab=None,
        status=200,
        tried=None,
        notice="",
    ):
        """The editor showing ``draft`` (default: the saved rules); ``data`` is what was typed,
        shown in the cards that have a problem."""
        errors = errors or {}
        built = editor_page.build(
            draft or rule_set.definition,
            rule_set.league_type,
            data=data,
            errors=errors,
            focus=focus,
            counts=preview.map_counts(rule_set, rule_set.definition),
        )
        keys = [t["key"] for t in built["tabs"]]
        broken = next((t["key"] for t in built["tabs"] if t["n_problems"]), None)
        wanted = self.request.GET.get("tab")
        active = tab or broken or (wanted if wanted in keys else keys[0])
        base = self.request.get_full_path().split("#")[0].split("?")[0]
        keep = f"next={quote(safe_next_url(self.request))}&" if safe_next_url(self.request) else ""
        tabs = [
            (
                t["key"],
                t["label"] + (f" · {t['n_problems']} to fix" if t["n_problems"] else ""),
                f"{base}?{keep}tab={t['key']}",
            )
            for t in built["tabs"]
        ]
        try_run = (data or {}).get("try_run") or ""
        changes, removed = editor.changes(rule_set.definition, draft or rule_set.definition)
        ctx = self.get_context_data(
            rule_set=rule_set,
            editor_tabs=tab_list(active, tabs),
            tabs=built["tabs"],
            active_tab=active,
            can_try=self.can_try,
            try_choices=preview.run_choices(rule_set) if self.can_try else [],
            try_run=try_run,
            tried=tried,
            draft_json=json.dumps(draft or rule_set.definition, separators=(",", ":")),
            problems=self.problem_links(draft or rule_set.definition, errors)
            if status == 400
            else [],
            notice=notice,
            changes=changes,
            removed=removed,
            page_errors=list(page_errors),
            is_draft=bool(changes) or bool(data and errors),
            back_url=self.back_url(),
            next_url=safe_next_url(self.request),
            used_by=library.used_by(rule_set),
            copies=rule_set.copies.count() if rule_set.is_library else 0,
        )
        return self.render_to_response(ctx, status=status)

    def problem_links(self, draft, errors):
        """The "Not saved" summary: one line per card with a problem, naming the card."""
        links = []
        for (section, i), found in sorted(errors.items()):
            text = next(iter(found.values()))
            title = "Final score" if section == "final" else draft[section][i].get("label", "")
            if title and not text.startswith(title):
                text = f"{title}: {text[:1].lower()}{text[1:]}"
            links.append(
                {"id": f"{section}-{i}" if section != "final" else "final-0", "text": text}
            )
        return links

    def get(self, request, *args, **kwargs):
        return self.page(self.rule_set())

    def save_draft(self, request):
        rule_set = self.rule_set()
        data = editor.flat(request.POST)
        draft, errors = editor.read_draft(rule_set.definition, data, rule_set.league_type)
        action = data.get("action", "save")
        shown = {"draft": draft, "data": data}
        if action.partition(":")[0] in ("add", "remove", "up", "down", "restore"):
            section = action.split(":")[1]
            tab = next((t[0] for t in editor.TABS if section in t[2]), None)
            size = len(draft[section])
            try:
                focus = editor.act(draft, action, rule_set.definition)
            except editor.CardError as exc:
                return self.page(
                    rule_set, **shown, errors=errors, notice=str(exc), tab=tab, focus=exc.at
                )
            # What was typed into a card, and its problem, move with the card.
            data, errors = editor.follow(
                data, errors, section, editor.moved_to(action, focus, size)
            )
            return self.page(rule_set, draft=draft, data=data, errors=errors, focus=focus, tab=tab)
        if not errors:
            errors, page_errors = editor.problems(draft)
        else:
            page_errors = []
        if errors or page_errors:
            return self.page(rule_set, **shown, errors=errors, page_errors=page_errors, status=400)
        if action == "try":
            tried = preview.try_it(rule_set, draft, data.get("try_run"))
            return self.page(rule_set, **shown, tried=tried or {"error": "Nothing to try yet."})
        if draft != rule_set.definition:
            rule_set.definition = draft
            rule_set.save(update_fields=["definition", "updated_at"])
            messages.success(
                request, "Saved. Runs already scored keep the rules they were scored with."
            )
        else:
            messages.info(request, "Nothing to save: there are no changes.")
        return redirect(request.get_full_path())


class RuleSetEditView(
    TournamentLockedPostMixin,
    EditorMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A tournament's rule set, opened from a stage's Rules page."""

    required_caps = Cap.LEAGUE_CONFIGURE

    def _stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet,
            pk=self.kwargs["rule_set"],
            tournament=self.tournament,
            league_type=self._stage().stage_type,
            archived=False,
        )

    @property
    def can_try(self):
        return bool(preview.stages_of(self.rule_set()))

    def rules_url(self):
        stage = self._stage()
        return reverse(
            "rescue:stage_rules",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )

    def list_url(self):
        return self.rules_url() + "?tab=templates"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            tournament=self.tournament,
            stage=self._stage(),
            rules_url=self.rules_url(),
            base_template="tournament/_base_tournament.html",
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        return self.save_draft(request)


class LibraryEditView(SiteAdminRequiredMixin, EditorMixin, TemplateView):
    def get_context_data(self, **kwargs):
        return super().get_context_data(base_template="documents/_site_frame.html", **kwargs)

    def rule_set(self):
        return get_object_or_404(
            RescueRuleSet, pk=self.kwargs["pk"], tournament__isnull=True, archived=False
        )

    def list_url(self):
        return reverse("rescue_rules:library")

    def post(self, request, *args, **kwargs):
        return self.save_draft(request)


class StageRulesView(
    TournamentLockedPostMixin,
    RuleSetListMixin,
    CapabilityRequiredMixin,
    StageScopedMixin,
    TemplateView,
):
    """A run stage's rules, in two tabs: the active rule set (its elements, version status, Edit,
    Re-score) and the templates (this tournament's rule sets and the library, with "Use for this
    stage")."""

    required_caps = Cap.LEAGUE_CONFIGURE
    template_name = "rescue/stage_rules.html"
    carry = ("tab",)

    @property
    def tournament_scope(self):
        return self.tournament

    @property
    def fixed(self):
        """The rule sets that fit this stage: its league type and variant, main competition."""
        stage = self._stage()
        return {
            "league_type": stage.stage_type,
            "variant": wanted_variant(stage),
            "kind": RescueRuleSet.Kind.STANDARD,
        }

    def _stage(self):
        return _require_run_stage(_require_rescue_stage(self.stage))

    @property
    def tab(self):
        return "templates" if self.request.GET.get("tab") == "templates" else "active"

    def page_url(self, tab="active"):
        stage = self._stage()
        url = reverse(
            "rescue:stage_rules",
            kwargs={"slug": self.tournament.slug, "abbrev": stage.league.abbrev, "pk": stage.pk},
        )
        return url if tab == "active" else f"{url}?tab={tab}"

    def edit_url(self, row):
        stage = self._stage()
        return reverse(
            "rescue:rule_set_edit",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": stage.league.abbrev,
                "pk": stage.pk,
                "rule_set": row.pk,
            },
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        stage = self._stage()
        try:
            current = rule_set_for(stage)
        except NoRuleSet:
            current = None
        ctx.update(
            tournament=self.tournament,
            league=stage.league,
            stage=stage,
            active_rule_set=current,
            tab=self.tab,
            tabs=tab_list(
                self.tab,
                [
                    ("active", "Active rule set", self.page_url()),
                    ("templates", "Rule sets", self.page_url("templates")),
                ],
            ),
            stage_url=reverse(
                "rescue:stage",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": stage.league.abbrev,
                    "pk": stage.pk,
                },
            ),
            is_site_admin=self.request.user.is_superuser,
        )
        if self.tab == "templates":
            ctx.update(self.list_context(), usable_type=stage.stage_type)
        elif current:
            stale = sum(rescore.stale_counts(stage).values())
            ctx.update(
                stale=stale,
                kept=rescore.older_counts(stage) - stale,
                elements=current.definition["elements"],
                edit_url=append_next(self.edit_url(current), self.request.get_full_path()),
            )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        if request.POST.get("action") != "use":
            return self.apply_action(request, redirect(self.page_url("templates")))
        row = get_object_or_404(
            RescueRuleSet,
            pk=request.POST.get("rule_set") or 0,
            tournament=self.tournament,
            league_type=stage.stage_type,
            kind=RescueRuleSet.Kind.STANDARD,
            archived=False,
        )
        RescueStageRules.objects.update_or_create(stage=stage, defaults={"rule_set": row})
        messages.success(
            request, f"{stage.name} now scores with {row.name}. Nothing was re-scored."
        )
        return redirect(self.page_url())


class StageRescoreView(StageRulesView):
    """Confirm page of "Re-score with the current rules": old and new score per run."""

    template_name = "rescue/stage_rescore.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["rows"] = rescore.plan(self._stage())
        ctx["writable"] = sum(1 for r in ctx["rows"] if r.new is not None)
        return ctx

    def locked_post(self, request, *args, **kwargs):
        stage = self._stage()
        count = rescore.apply(stage)
        messages.success(request, f"Re-scored {count} run{'s' if count != 1 else ''}.")
        return redirect(
            "rescue:stage", slug=self.tournament.slug, abbrev=stage.league.abbrev, pk=stage.pk
        )


def rules_card(stage, caps) -> dict | None:
    """The Rules card of a run stage's page, or None for a stage without rules."""
    try:
        rule_set = rule_set_for(stage)
    except NoRuleSet:
        return None
    can_configure = "league.configure" in caps
    return {
        "rule_set": rule_set,
        "elements": len(rule_set.definition["elements"]),
        # Scoring the runs on older rules is for staff who see the card, not every visitor.
        "stale_runs": sum(rescore.stale_counts(stage).values()) if can_configure else 0,
        "can_configure": can_configure,
    }

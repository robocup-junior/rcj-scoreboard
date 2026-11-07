"""The Documents hub and the document settings pages (#402, #529).

One hub for every sport: a card per league, a row per document, with the host's setup of each
document (requirement, hand-in mode, deadline, late rule, rubric, ranking weight). A league has the documents its host adds; nothing is added by itself.
"""

import json
from copy import deepcopy
from datetime import datetime
from decimal import Decimal, InvalidOperation
from types import SimpleNamespace

from django.contrib import messages
from django.db import transaction
from django.db.models import Count, Q
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView, View

from core import wizard
from core.archive import locks_tournament
from core.mixins import CapabilityRequiredMixin, LeagueScopedMixin, TournamentScopedMixin
from core.models import League, Team, tournament_tz
from core.richtext import sanitize_host_html
from core.roles import Cap, Sport
from documents.conflicts import RULES
from documents.deadlines import AOE_VALUE, deadline_shortcuts, deadline_text, zone_choices, zone_tz
from documents.forms import CabinetFileUploadForm, DocumentForm, TeamDocumentForm, name_taken
from documents.models import (
    DOCUMENT_FILE_QUESTION_TYPES,
    CabinetFile,
    Document,
    DocumentType,
    ReviewAssignment,
    ReviewBlock,
    Reviewer,
    Submission,
    SubmissionVersion,
)
from documents.review import review_path, sync_review_blocks
from documents.scope import leagues_for, wide_sports
from documents.scoring import (
    TOLERANCE,
    counting_documents,
    counting_of,
    effective_weights,
    weight_problems,
)
from documents.submissions import handin_mail_status, submission_rows
from documents.submit import CABINET_LINK_RE, builder_can_load, choice_keys, choice_labels
from documents.types import (
    TYPE_FIELDS,
    add_document,
    add_wide_document,
    link_shared,
    reset_to_type,
    type_differences,
    types_for_everyone,
    types_for_league,
)

# ---------------------------------------------------------------------------
# Host: per-team state of one document
# ---------------------------------------------------------------------------


class DocumentTeamsView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Every team of a league with its hand-in state for one document (enabled, public,
    deadline, penalty), each row a single-row-edit form: the row to update is the ``team_pk``
    POST field on this same URL (mirrors ``CabinetFolderView``'s delete-vs-upload
    discrimination), plus a copy-able portal link per team.

    Searchable by team name entirely client-side (``static/js/rescue_team_access_filter.js``,
    live on every keystroke, no server round-trip): the view always renders every team, and
    ``?q=...`` only seeds the search box (a deep link, and the no-JS fallback)."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/teams.html"

    @cached_property
    def config(self):
        return get_object_or_404(Document, league=self.league, pk=self.kwargs["pk"])

    def get(self, request, *args, **kwargs):
        return render(request, self.template_name, self._context())

    def post(self, request, *args, **kwargs):
        team = get_object_or_404(Team, pk=request.POST.get("team_pk"), league=self.league)
        document, _created = Submission.objects.get_or_create(
            portal=team.portal, document=self.config
        )
        form = self._row_form(team, document, data=request.POST)
        if form.is_valid():
            form.save()
            messages.success(request, f"Updated document access for {team.name}.")
            return redirect(self._list_url())
        # Every row has the same fields, so name the team in the summary
        # links. Relabel the cached bound fields: is_valid() already built them.
        for bound_field in form:
            bound_field.label = f"{team.name} \u00b7 {bound_field.label}"
        return render(
            request,
            self.template_name,
            self._context(error_team_pk=team.pk, error_form=form),
            status=400,
        )

    def _list_url(self):
        url = reverse(
            "documents:teams",
            kwargs={
                "slug": self.tournament.slug,
                "abbrev": self.league.abbrev,
                "pk": self.config.pk,
            },
        )
        query = self.request.GET.urlencode()
        return f"{url}?{query}" if query else url

    def _row_form(self, team, document, data=None):
        # One form per row on a single page: per-row ids keep them unique
        # and let the "Not saved" summary link to the failing row's input.
        form = TeamDocumentForm(
            data, instance=document, tournament=self.tournament, auto_id=f"id_team{team.pk}_%s"
        )
        # HTML5 form="..." attribute lets each row's inputs live inside the
        # <table> while submitting to a same-named empty <form> placed
        # outside it -- valid markup for "one form per table row" without
        # nesting <form> inside <tr>. See teams.html.
        form_id = f"doc-row-{team.pk}"
        for field in form.fields.values():
            field.widget.attrs["form"] = form_id
        return form

    def _context(self, error_team_pk=None, error_form=None):
        documents_by_team = {
            d.portal.team_id: d
            for d in Submission.objects.filter(document=self.config).select_related("portal")
        }
        rows = []
        for team in self.league.teams.select_related("portal").order_by("name"):
            document = documents_by_team.get(team.pk)
            if error_team_pk == team.pk:
                form = error_form
            else:
                form = self._row_form(team, document or Submission(portal_id=None))
            rows.append({"team": team, "document": document, "form": form})
        return {
            "tournament": self.tournament,
            "league": self.league,
            "config": self.config,
            "error_form": error_form,
            "q": (self.request.GET.get("q") or "").strip(),
            "rows": rows,
            "settings_url": reverse(
                "documents:settings",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": self.league.abbrev,
                    "pk": self.config.pk,
                },
            ),
        }


#: The two groups above the leagues on the Items tab (P-M3): who they reach, their title and the
#: line under it. ``sport`` is what ``Document.sport`` holds for their items.
WIDE_GROUPS = (
    ("everyone", "", "Everyone", "Items every team hands in, all sports. Unscored items only."),
    (
        "soccer",
        League.Type.SOCCER,
        "All soccer teams",
        "Items every soccer team hands in. Unscored items only.",
    ),
)
WIDE_SPORTS = {key: sport for key, sport, _title, _sub in WIDE_GROUPS}


def materials_tabs(tournament, active, sport=""):
    """The tab bar of the Documents area: Documents, Hand-ins by team, Mail texts, Reviewers,
    Shared files. ``sport`` keeps the sidebar on that sport's entry."""
    slug = tournament.slug
    tabs = [
        ("items", "Documents", "documents:hub"),
        ("submissions", "Hand-ins by team", "documents:submissions"),
        ("mail_texts", "Mail texts", "documents:mail_texts"),
        ("reviewers", "Reviewers", "documents:reviewers"),
        ("types", "Types", "documents:tournament_types"),
        ("files", "Shared files", "cabinet:browse"),
    ]
    query = f"?sport={sport}" if sport else ""
    return [
        {
            "key": key,
            "label": label,
            "url": reverse(name, kwargs={"slug": slug}) + query,
            "active": key == active,
        }
        for key, label, name in tabs
    ]


def hand_in_text(config) -> str:
    """``File · pdf, png · 20 MB``: how an item is handed in, in one line."""
    parts = [config.get_hand_in_display()]
    if config.hand_in == Document.HandIn.FILE:
        if config.file_formats:
            parts.append(", ".join(config.file_formats))
        if config.max_file_mb:
            parts.append(f"{config.max_file_mb} MB")
    return " \u00b7 ".join(parts)


def _deadline_date(config, tournament) -> str:
    """The item's deadline as a ``YYYY-MM-DD`` date in the zone it was set in ("" for none)."""
    if not config.default_deadline:
        return ""
    return f"{timezone.localtime(config.default_deadline, zone_tz(config.deadline_zone, tournament)):%Y-%m-%d}"


def _zone_value(zone, tournament) -> str:
    """The value the zone list uses for a stored zone: blank means the tournament's own."""
    return zone or tournament_tz(tournament).key


def _stored_zone(zone, tournament) -> str:
    return "" if zone == tournament_tz(tournament).key else zone


def _local_deadline(date_text, time_text, zone, tournament):
    """The aware datetime for a posted date and time read in ``zone``; ``None`` when unreadable."""
    try:
        naive = datetime.strptime(f"{date_text} {time_text or '23:59'}", "%Y-%m-%d %H:%M")
    except ValueError:
        return None
    return naive.replace(tzinfo=zone_tz(_stored_zone(zone, tournament), tournament))


class DocumentsTabMixin(CapabilityRequiredMixin):
    """The capability and the tab bar every tab of the Documents area shares. ``?sport=`` keeps
    one sport's leagues and its sidebar entry."""

    required_caps = Cap.DOCS_CONFIGURE
    active_tab = "items"

    @cached_property
    def sport(self) -> str:
        sport = self.request.GET.get("sport", "")
        return sport if sport in League.Type.values else ""

    def leagues(self, *, all_sports=False) -> list:
        """The leagues the caller configures documents in (of ``?sport=``, unless
        ``all_sports``)."""
        sport = None if all_sports else self.sport or None
        return list(
            leagues_for(self.request.user, self.tournament, Cap.DOCS_CONFIGURE, sport).order_by(
                "order", "name"
            )
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tabs"] = materials_tabs(self.tournament, self.active_tab, self.sport)
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        return ctx


class DocumentsHubView(DocumentsTabMixin, TemplateView):
    """The Documents tab: one card per league with its documents as rows, its prompts, its
    weights and its mail strip, and the deadline bar that sets one deadline on the ticked rows.
    ``?sport=`` narrows it to one sport's leagues."""

    template_name = "documents/hub.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        configs_by_league = {}
        with_type = Document.objects.select_related("type").prefetch_related(
            "review_blocks__questions"
        )
        for c in with_type.filter(league__in=leagues):
            configs_by_league.setdefault(c.league_id, []).append(c)
        # The documents with no league of their own: for everyone, or for all soccer teams.
        wide_groups = self._wide_groups()
        wide_by_sport = {}
        if wide_groups:
            for c in with_type.filter(tournament=self.tournament, league__isnull=True):
                wide_by_sport.setdefault(c.sport, []).append(c)
        every = [
            c for configs in [*configs_by_league.values(), *wide_by_sport.values()] for c in configs
        ]
        handed_in = dict(
            Submission.objects.filter(document__in=every, submitted_at__isnull=False)
            .values_list("document")
            .annotate(n=Count("pk"))
        )
        late = dict(
            Submission.objects.filter(document__in=every, late=True)
            .values_list("document")
            .annotate(n=Count("pk"))
        )
        kept_on_time = dict(
            Submission.objects.filter(document__in=every, late=True)
            .filter(versions__late=False)
            .values_list("document")
            .annotate(n=Count("pk", distinct=True))
        )
        teams = dict(
            League.objects.filter(pk__in=[lg.pk for lg in leagues])
            .annotate(n=Count("teams"))
            .values_list("pk", "n")
        )
        reviewers = dict(
            Reviewer.objects.filter(league__in=leagues)
            .values_list("league")
            .annotate(n=Count("pk"))
        )
        shared = {}
        for c in every:
            if c.shared_key:
                shared.setdefault(c.shared_key, []).append(c.league_id)
        abbrevs = {lg.pk: lg.abbrev for lg in leagues}
        blank_rubric = {
            pk
            for pk in Document.objects.filter(
                pk__in=[c.pk for c in every], review_blocks__isnull=True
            ).values_list("pk", flat=True)
        }

        def cell_of(config, league, weights=None):
            scored_no_rubric = (
                config.is_on
                and config.counts_toward_ranking
                and not config.is_unscored
                and config.pk in blank_rubric
            )
            return {
                "config": config,
                "handed_in": handed_in.get(config.pk, 0),
                "late": late.get(config.pk, 0),
                "on_time_kept": kept_on_time.get(config.pk, 0),
                "changed": bool(type_differences(config)),
                "custom": config.type_id is None,
                "hand_in_text": hand_in_text(config),
                "deadline_date": _deadline_date(config, self.tournament),
                "no_deadline": config.is_on and not config.default_deadline,
                "rubric_missing": scored_no_rubric,
                "max_points": (config.scoring or {}).get("max_points"),
                "weight": (weights or {}).get(config.pk),
                "weight_input": bool(weights) and len(weights) > 1,
                "shared_with": sorted(
                    abbrevs.get(lid, "")
                    for lid in shared.get(config.shared_key, [])
                    if league is None or lid != league.pk
                )
                if config.shared_key
                else [],
            }

        rows = []
        for key, sport, title, sub in wide_groups:
            configs = wide_by_sport.get(sport, [])
            cells = [cell_of(c, None) for c in configs]
            on = [c for c in configs if c.is_on]
            no_deadline = sum(1 for cell in cells if cell["no_deadline"])
            rows.append(
                {
                    "wide": key,
                    "league": SimpleNamespace(pk=key, abbrev=title, name=sub),
                    "cells": cells,
                    "types": list(types_for_everyone(self.tournament)) if key == "everyone" else [],
                    "team_count": None,
                    "mail": None,
                    "prompts": (
                        [f"{no_deadline} of {len(on)} documents have no deadline"]
                        if no_deadline
                        else []
                    ),
                    "done": bool(on) and not no_deadline,
                    "item_count": len(on),
                    "reviewer_count": 0,
                    "handed_in": sum(cell["handed_in"] for cell in cells),
                    "weights": None,
                    "deadlines": [],
                }
            )
        for league in leagues:
            configs = configs_by_league.get(league.pk, [])
            counting = counting_of(configs)
            weights = effective_weights(counting)
            problems = weight_problems(configs)
            cells = [cell_of(c, league, weights) for c in configs]
            on = [c for c in configs if c.is_on]
            mail = handin_mail_status(league) if on else None
            no_deadline = sum(1 for cell in cells if cell["no_deadline"])
            no_rubric = [cell["config"].name for cell in cells if cell["rubric_missing"]]
            prompts = []
            if not configs:
                prompts.append("No documents yet")
            else:
                if no_deadline:
                    prompts.append(f"{no_deadline} of {len(on)} documents have no deadline")
                if no_rubric:
                    prompts.append(
                        f"{', '.join(no_rubric)} has no rubric"
                        if len(no_rubric) == 1
                        else f"{len(no_rubric)} documents have no rubric"
                    )
                if not reviewers.get(league.pk):
                    prompts.append("No reviewers")
                if mail is not None and not mail["sent"]:
                    prompts.append("Links not sent")
                prompts.extend(problems)
            total = sum(weights.values(), Decimal(0))
            rows.append(
                {
                    "league": league,
                    "cells": cells,
                    "types": list(types_for_league(self.tournament, league)),
                    "team_count": teams.get(league.pk, 0),
                    "mail": mail,
                    "prompts": prompts,
                    "done": bool(on) and not prompts,
                    "item_count": len(on),
                    "reviewer_count": reviewers.get(league.pk, 0),
                    "handed_in": sum(cell["handed_in"] for cell in cells),
                    "weights": {
                        "count": len(counting),
                        "ok": not problems,
                        "text": f"Weights: {total.normalize():f}% \u2713"
                        if not problems
                        else " ".join(problems),
                    }
                    if counting
                    else None,
                    "deadlines": sorted(
                        {
                            cell["config"].default_deadline
                            for cell in cells
                            if cell["config"].default_deadline
                        }
                    ),
                }
            )
        shortcuts = deadline_shortcuts(self.tournament)
        ctx.update(
            {
                "rows": rows,
                "shortcuts": shortcuts,
                "zones": zone_choices(self.tournament),
                "zone_default": AOE_VALUE,
                "tournament_zone": tournament_tz(self.tournament).key,
                "requirements": Document.Requirement.choices,
                "has_leagues": bool(leagues),
            }
        )
        return ctx

    def _wide_groups(self):
        """The "Everyone" and "All soccer teams" groups the caller may edit; they show on the
        page of every sport and of soccer."""
        if self.sport not in ("", League.Type.SOCCER):
            return ()
        return tuple(g for g in WIDE_GROUPS if g[1] in wide_sports(self.staff))

    def _back(self):
        url = reverse("documents:hub", kwargs={"slug": self.tournament.slug})
        return redirect(f"{url}?sport={self.sport}" if self.sport else url)

    def post(self, request, *args, **kwargs):
        action = request.POST.get("action")
        if action == "add_item":
            return self._add_item(request)
        if action == "set_requirement":
            return self._set_requirement(request)
        if action == "set_deadline":
            return self._set_deadline(request)
        if action == "bulk_deadline":
            return self._bulk_deadline(request)
        if action == "save_weights":
            return self._save_weights(request)
        return self._back()

    def _item(self, pk):
        """The document ``pk``, when the caller configures its league (or, with no league, may
        edit documents for everyone)."""
        wide = Q(league__isnull=True, sport__in=wide_sports(self.staff))
        return (
            Document.objects.filter(
                Q(league__in=leagues_for(self.request.user, self.tournament, Cap.DOCS_CONFIGURE))
                | wide,
                pk=pk if str(pk).isdigit() else 0,
                tournament=self.tournament,
            )
            .select_related("league")
            .first()
        )

    @locks_tournament
    def _set_requirement(self, request):
        config = self._item(request.POST.get("item"))
        value = request.POST.get("requirement")
        if config is None or value not in dict(Document.Requirement.choices):
            raise Http404
        config.requirement = value
        config.save(update_fields=["requirement"])
        return self._back()

    @locks_tournament
    def _set_deadline(self, request):
        """The inline date of one row: the time and zone it already has (23:59 AoE for a row
        without a deadline); a blank date clears it."""
        config = self._item(request.POST.get("item"))
        if config is None:
            raise Http404
        back = self._back()
        date_text = (request.POST.get("date") or "").strip()
        if not date_text:
            config.default_deadline = None
        else:
            if config.default_deadline:
                zone = config.deadline_zone
                local = timezone.localtime(config.default_deadline, zone_tz(zone, self.tournament))
                time_text = f"{local:%H:%M}"
            else:
                zone, time_text = AOE_VALUE, "23:59"
            deadline = _local_deadline(
                date_text, time_text, _zone_value(zone, self.tournament), self.tournament
            )
            if deadline is None:
                messages.error(
                    request, "That date could not be read; the deadline was not changed."
                )
                return back
            config.default_deadline = deadline
            config.deadline_zone = zone
        config.save(update_fields=["default_deadline", "deadline_zone"])
        return back

    def _bulk_deadline(self, request):
        """The bar's button: one deadline on the ticked rows. Rows that already have another
        deadline are listed on a red confirmation first; its tick "Keep rows that already have
        a deadline" leaves them alone."""
        post = request.POST
        back = self._back()
        ids = [i for i in post.getlist("items") if i.isdigit()]
        configs = [c for c in map(self._item, ids) if c is not None]
        zone = post.get("zone") or AOE_VALUE
        if zone not in {value for value, _ in zone_choices(self.tournament)}:
            messages.error(request, "Pick a time zone from the list.")
            return back
        deadline = _local_deadline(
            post.get("date", ""), post.get("time", ""), zone, self.tournament
        )
        if deadline is None:
            messages.error(request, "Pick a date for the deadline first.")
            return back
        if not configs:
            messages.error(request, "Tick the rows the deadline is for first.")
            return back
        replaced = [c for c in configs if c.default_deadline and c.default_deadline != deadline]
        if replaced and not post.get("confirmed"):
            return render(
                request,
                "documents/deadline_confirm.html",
                {
                    "tournament": self.tournament,
                    "tabs": materials_tabs(self.tournament, "items", self.sport),
                    "sport": self.sport,
                    "replaced": [
                        {
                            "config": c,
                            "old": deadline_text(
                                c.default_deadline, c.deadline_zone, self.tournament
                            ),
                            "new": deadline_text(
                                deadline, _stored_zone(zone, self.tournament), self.tournament
                            ),
                        }
                        for c in replaced
                    ],
                    "total": len(configs),
                    "ids": [c.pk for c in configs],
                    "date": post.get("date"),
                    "time": post.get("time"),
                    "zone": zone,
                },
            )
        return self._apply_deadline(
            request, configs, deadline, zone, keep=bool(post.get("keep_existing"))
        )

    @locks_tournament
    def _apply_deadline(self, request, configs, deadline, zone, keep):
        changed = 0
        for config in configs:
            if keep and config.default_deadline:
                continue
            config.default_deadline = deadline
            config.deadline_zone = _stored_zone(zone, self.tournament)
            config.save(update_fields=["default_deadline", "deadline_zone"])
            changed += 1
        messages.success(
            request, f"Set the deadline on {changed} document{'s' if changed != 1 else ''}."
        )
        return self._back()

    @locks_tournament
    def _save_weights(self, request):
        """One league's weights, all at once: refused unless they add up to 100%."""
        league = next(
            (
                lg
                for lg in self.leagues(all_sports=True)
                if str(lg.pk) == request.POST.get("league")
            ),
            None,
        )
        if league is None:
            raise Http404
        documents = counting_documents(league)
        weights = {}
        for config in documents:
            raw = (request.POST.get(f"weight_{config.pk}") or "").strip().replace(",", ".")
            try:
                value = Decimal(raw)
            except InvalidOperation:
                value = None
            if value is None or not value.is_finite() or not 0 <= value <= 100:
                messages.error(
                    request,
                    f"Give {config.name} a weight between 0 and 100%. Nothing was saved.",
                )
                return self._back()
            weights[config.pk] = value.quantize(Decimal("0.01"))
        total = sum(weights.values(), Decimal(0))
        if documents and abs(total - 100) > TOLERANCE:
            messages.error(
                request,
                f"Weights add up to {total.normalize():f}%, must be 100%. Nothing was saved.",
            )
            return self._back()
        for config in documents:
            config.ranking_weight = weights[config.pk]
            config.save(update_fields=["ranking_weight"])
        messages.success(request, f"Saved the weights of {league.abbrev}.")
        return self._back()

    @locks_tournament
    def _add_item(self, request):
        """ "Add document": from one of the tournament's types, or an empty document with a
        name. The target is a league, or the Everyone / All soccer teams group (no league:
        unscored, from a type of scope Everyone, Everyone group only, or empty)."""
        target = request.POST.get("league")
        if target in WIDE_SPORTS:
            league, sport = None, WIDE_SPORTS[target]
            if sport not in wide_sports(self.staff):
                raise Http404
            offered = (
                types_for_everyone(self.tournament)
                if target == "everyone"
                else DocumentType.objects.none()
            )
        else:
            league = next(
                (lg for lg in self.leagues(all_sports=True) if str(lg.pk) == target), None
            )
            if league is None:
                raise Http404
            offered = types_for_league(self.tournament, league)
        raw = request.POST.get("type") or ""
        doc_type = offered.filter(pk=raw).first() if raw.isdigit() else None
        if raw and doc_type is None:
            raise Http404  # a type that is not on offer
        name = (request.POST.get("name") or "").strip()
        back = self._back()
        chosen = name or (doc_type.name if doc_type else "")
        if not chosen:
            messages.error(request, "Give the new document a name.")
            return back
        if name_taken(league, chosen, tournament=self.tournament):
            messages.error(
                request,
                f"{league.abbrev} already has a document called {chosen}."
                if league
                else f"There is already a document for everyone called {chosen}.",
            )
            return back
        if league is None:
            config = add_wide_document(self.tournament, doc_type, name or None, sport)
            messages.success(request, f"Added {config.name}.")
            return redirect("documents:settings_wide", slug=self.tournament.slug, pk=config.pk)
        config = add_document(league, doc_type, name or None)
        messages.success(request, f"Added {config.name} to {league.abbrev}.")
        return redirect(
            "documents:settings", slug=self.tournament.slug, abbrev=league.abbrev, pk=config.pk
        )


class MailTextsView(DocumentsTabMixin, TemplateView):
    """The Mail texts tab: the two saved texts with a preview as the sample team gets them."""

    template_name = "documents/mail_texts.html"
    active_tab = "mail_texts"

    def get_context_data(self, **kwargs):
        from core.mail_texts import ensure_mail_texts, render_preview

        ctx = super().get_context_data(**kwargs)
        texts = ensure_mail_texts(self.tournament) if not self.tournament.is_archived else {}
        ctx["mail_texts"] = [
            {
                "purpose": purpose,
                "text": text,
                "preview": render_preview(self.tournament, text.subject, text.html_body),
            }
            for purpose, text in texts.items()
        ]
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from core.mail_texts import ensure_mail_texts

        text = ensure_mail_texts(self.tournament).get(request.POST.get("purpose"))
        back = redirect("documents:mail_texts", slug=self.tournament.slug)
        if text is None:
            messages.error(request, "Pick one of the mail texts to save.")
            return back
        subject = (request.POST.get("subject") or "").strip()
        if not subject:
            messages.error(request, "The subject cannot be empty; nothing was saved.")
            return back
        text.subject = subject
        text.html_body = sanitize_host_html(request.POST.get("html_body") or "")
        text.save(update_fields=["subject", "html_body"])
        messages.success(request, f"Saved the {text.name.lower()} text.")
        return back


class ReviewersView(DocumentsTabMixin, TemplateView):
    """The Reviewers tab: who reviews each league, the reviewer conflict rules, and where the
    role is granted."""

    template_name = "documents/reviewers.html"
    active_tab = "reviewers"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        leagues = self.leagues()
        by_league = {}
        for row in Reviewer.objects.filter(league__in=leagues).select_related("user"):
            by_league.setdefault(row.league_id, []).append(row.user)
        ctx.update(
            {
                "leagues": [
                    {"league": league, "reviewers": by_league.get(league.pk, [])}
                    for league in leagues
                ],
                "conflict_rules": [
                    (key, text, key not in (self.tournament.materials_conflicts_off or []))
                    for key, text in RULES.items()
                ],
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        on = set(request.POST.getlist("rules")) & set(RULES)
        self.tournament.materials_conflicts_off = [rule for rule in RULES if rule not in on]
        self.tournament.save(update_fields=["materials_conflicts_off"])
        messages.success(request, "Reviewer conflict rules saved.")
        return redirect("documents:reviewers", slug=self.tournament.slug)


def scope_files(config):
    """The Cabinet files an item can attach: its league's folder, the Everyone folder and its
    sport's folder (the item's scope, P-M5)."""
    sport = config.league.league_type if config.league_id else config.sport
    scope = Q(league=None, team=None, sport="")
    if config.league_id:
        scope |= Q(league_id=config.league_id)
    if sport:
        scope |= Q(league=None, team=None, sport=sport)
    return CabinetFile.objects.filter(tournament_id=config.tournament_id).filter(scope)


def sync_linked_files(config):
    """Rebuild ``config.linked_files`` from the Cabinet links in its description. Only files of
    the item's scope count; anything else in the text stays a dead link."""
    wanted = {int(pk) for pk in CABINET_LINK_RE.findall(config.description or "")}
    config.linked_files.set(scope_files(config).filter(pk__in=wanted))


class ItemScopeMixin:
    """Lets an item view serve the league URL (``leagues/<abbrev>/documents/<pk>/...``) and the
    league-less one (``documents/<pk>/...``) of an item for everyone or for all soccer
    teams (P-M3). ``self.league`` is ``None`` on the second; list this mixin before the league
    mixins."""

    capability_sport = Sport.SOCCER

    @cached_property
    def league(self):
        if "abbrev" not in self.kwargs:
            return None
        return super().league

    def url_kwargs(self) -> dict:
        if self.league is None:
            return TournamentScopedMixin.url_kwargs(self)
        return super().url_kwargs()

    def scope_context(self) -> dict:
        if self.league is None:
            return TournamentScopedMixin.scope_context(self)
        return super().scope_context()

    def item_or_404(self):
        """The hand-in item of the URL: a row of the URL's league, or a league-less row of
        this tournament that reaches soccer teams."""
        if self.league is None:
            config = Document.objects.filter(
                tournament=self.tournament,
                league__isnull=True,
                sport__in=wide_sports(self.staff),
                pk=self.kwargs["pk"],
            ).first()
        else:
            config = Document.objects.filter(league=self.league, pk=self.kwargs["pk"]).first()
        if config is None:
            raise Http404
        return config

    def item_url(self, name, config=None, **extra):
        """URL of the view ``name`` (``settings``, ``delete``, ``files``) for the item in its
        scope as it is now."""
        config = config or self.item_or_404()
        if config.league_id:
            return reverse(
                f"documents:{name}",
                kwargs={
                    "slug": self.tournament.slug,
                    "abbrev": config.league.abbrev,
                    "pk": config.pk,
                    **extra,
                },
            )
        return reverse(
            f"documents:{name}_wide",
            kwargs={"slug": self.tournament.slug, "pk": config.pk, **extra},
        )


class ItemSettingsView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """One document of one league (or for everyone): settings, team-facing questions and rubric
    points."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/settings.html"

    def _config(self):
        config = self.item_or_404()
        return config.league, config

    def _scope_kwargs(self):
        leagues = leagues_for(self.request.user, self.tournament, Cap.DOCS_CONFIGURE)
        return {
            "wide": wide_sports(self.staff),
            "league_ids": set(leagues.values_list("pk", flat=True)),
        }

    def get(self, request, *args, **kwargs):
        league, config = self._config()
        form = DocumentForm(instance=config, tournament=self.tournament, **self._scope_kwargs())
        return render(request, self.template_name, self._context(league, config, form))

    def _save(self, request):
        league, config = self._config()
        form = DocumentForm(
            request.POST, instance=config, tournament=self.tournament, **self._scope_kwargs()
        )
        if form.is_valid():
            saved = form.save()
            sync_linked_files(saved)
            if form.cleaned_data.get("scope") == "together":
                link_shared(saved)
            messages.success(request, "Document saved.")
            return self._redirect(league)
        return render(request, self.template_name, self._context(league, config, form), status=400)

    @locks_tournament
    def post(self, request, *args, **kwargs):
        if request.POST.get("action") == "load_type_rubric":
            league, config = self._config()
            if config.type is None or not config.type.rubric:
                raise Http404
            with transaction.atomic():
                dropped = ReviewAssignment.objects.filter(review_block__document=config).count()
                sync_review_blocks(league, deepcopy(config.type.rubric), config=config)
                kept = ReviewAssignment.objects.filter(review_block__document=config).count()
            messages.success(
                request,
                "The rubric of the type was loaded. Your scoring settings stay."
                + (
                    f" {dropped - kept} reviewer assignment(s) of blocks that are gone were removed."
                    if dropped > kept
                    else ""
                ),
            )
            return self._redirect(league, stay=True)
        return self._save(request)

    def _redirect(self, league, *, stay=False):
        # In the wizard's hand-in step a saved material goes back to the team materials list,
        # where the other materials are set up (N81). Loading the rubric stays on the page.
        if not stay and wizard.on_step(self.request, self.tournament, "handin"):
            return redirect("documents:hub", slug=self.tournament.slug)
        # The scope may just have changed, so the URL follows the row as it is saved now.
        config = Document.objects.filter(pk=self.kwargs["pk"]).first() or self.item_or_404()
        return redirect(self.item_url("settings", config))

    def _context(self, league, config, form):
        # Seed the builder from the submitted blocks on an invalid POST so a failed save does
        # not discard the host's unsaved edits. JSON the builder cannot load falls back to the
        # saved blocks: the builder would start empty, and saving that empty builder writes
        # `[]`. The submitted text then reopens in the raw JSON editor so the host can fix it
        # instead of retyping it. A save made from the raw editor (``blocks_editor=json``, set
        # by the builder's submit handler) also reopens there even when the builder could load
        # it: the builder keeps only the keys it models, so loading would silently drop any
        # extra keys the host typed on the next save.
        builder_blocks = config.blocks
        raw_blocks_json = None
        if not form.is_bound and not builder_can_load(config.blocks):
            # Saved blocks the builder cannot read open in the raw editor, not as a blank
            # builder whose next save would write ``[]`` (V4-23).
            raw_blocks_json = json.dumps(config.blocks, indent=2)
        if form.is_bound:
            raw = form.data.get("blocks_json") or ""
            try:
                # Parse like ``clean_blocks_json``: blank means no blocks.
                submitted = json.loads(raw.strip() or "[]")
            except json.JSONDecodeError:
                submitted = None
            from_raw_editor = form.data.get("blocks_editor") == "json"
            if not from_raw_editor and builder_can_load(submitted):
                builder_blocks = submitted
            else:
                raw_blocks_json = raw
        sport = league.league_type if league is not None else ""
        ctx = {
            "tournament": self.tournament,
            "league": league,
            "config": config,
            "form": form,
            "builder_blocks": builder_blocks,
            "read_only": self.tournament.is_archived,
            "raw_blocks_json": raw_blocks_json,
        }
        pk = config.pk
        ctx.update(
            {
                "material": True,
                "material_label": config.name,
                "has_type_rubric": bool(config.type_id and config.type.rubric),
                "type_name": config.type.name if config.type_id else "",
                "picker_url": self.item_url("files", config),
                "delete_url": self.item_url("delete", config),
                "hub_url": reverse("documents:hub", kwargs={"slug": self.tournament.slug})
                + (f"?sport={sport}" if sport else ""),
                "teams_url": reverse(
                    "documents:teams",
                    kwargs={"slug": self.tournament.slug, "abbrev": league.abbrev, "pk": pk},
                )
                if league is not None
                else None,
                "not_set_up": False,
                "scope_label": config.scope_label,
                "import_teams_url": reverse(
                    "documents:import_teams", kwargs={"slug": self.tournament.slug}
                ),
                "results_url": (
                    reverse("documents:results", kwargs={"slug": self.tournament.slug, "pk": pk})
                    if self.staff.everything and choice_questions(config)
                    else None
                ),
                # Review pages belong to a league's rubric; an item for several leagues has none.
                "review_links": [
                    (label, review_path(page, self.tournament, league, item=pk))
                    for label, page in (
                        ("Rubric", "config"),
                        ("Reviewers", "assignments"),
                        ("Status", "status"),
                        ("Review queue", "queue"),
                    )
                ]
                if league is not None
                else [],
                "material_fields": [form[name] for name in DocumentForm.ORDER],
            }
        )
        return ctx


def choice_questions(config) -> list[dict]:
    """The ``choice`` questions of ``config``'s form, in order. Blocks the builder cannot read
    (a ``null`` entry an older save left) are skipped."""
    return [
        q
        for block in config.blocks or []
        if isinstance(block, dict) and isinstance(block.get("questions"), list)
        for q in block["questions"]
        if isinstance(q, dict) and q.get("type") == "choice"
    ]


class ImportTeamsView(CapabilityRequiredMixin, TournamentScopedMixin, View):
    """GET: the tournament's teams as JSON for the "Import teams..." dialog of a choice question
    (P-M12): every team with its league, regions and organizations. The dialog filters them in
    the page."""

    required_caps = Cap.DOCS_CONFIGURE
    http_method_names = ["get"]

    def get(self, request, *args, **kwargs):
        leagues = list(
            leagues_for(request.user, self.tournament, Cap.DOCS_CONFIGURE).order_by("order", "name")
        )
        teams = Team.objects.filter(league__in=leagues).select_related("league")
        return JsonResponse(
            {
                "leagues": [
                    {
                        "abbrev": lg.abbrev,
                        "name": lg.name,
                        "soccer": lg.league_type == League.Type.SOCCER,
                    }
                    for lg in leagues
                ],
                "teams": [
                    {
                        "id": t.pk,
                        "name": t.name,
                        "league": t.league.abbrev,
                        "regions": list(t.regions or []),
                        "organizations": list(t.organizations or []),
                    }
                    for t in sorted(teams, key=lambda t: (t.league.order, t.league.name, t.name))
                ],
            }
        )


class ItemResultsView(CapabilityRequiredMixin, TournamentScopedMixin, TemplateView):
    """The Results tab of an item with a choice question (P-M12), for hosts only: the votes per
    option, and under them each team's vote with its other answers (the "Why?")."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "documents/results.html"

    def _config(self):
        config = (
            Document.objects.filter(tournament=self.tournament, pk=self.kwargs["pk"])
            .select_related("league")
            .first()
        )
        if config is None or not choice_questions(config):
            raise Http404
        return config

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        reached = {
            row.team.pk for row in submission_rows(self.tournament) if row.config.pk == config.pk
        }
        documents = list(
            Submission.objects.filter(document=config, submitted_at__isnull=False)
            .select_related("portal__team__league")
            .order_by("portal__team__name")
        )
        questions = [
            q
            for block in config.blocks or []
            for q in block.get("questions") or []
            if q.get("type") not in ("explanationOnly",)
        ]
        tables = []
        for question in choice_questions(config):
            tally = {}
            for document in documents:
                for key in choice_keys(document.answers.get(question["question_id"])):
                    tally[key] = tally.get(key, 0) + 1
            labels = {o["key"]: o["label"] for o in question.get("options") or []}
            order = {o["key"]: i for i, o in enumerate(question.get("options") or [])}
            rows = sorted(
                (
                    {
                        "key": key,
                        "label": labels.get(key, "(an option that was removed)"),
                        "votes": n,
                    }
                    for key, n in tally.items()
                ),
                key=lambda r: (-r["votes"], order.get(r["key"], len(order)), r["label"]),
            )
            top = max((r["votes"] for r in rows), default=0)
            for row in rows:
                row["percent"] = round(100 * row["votes"] / top) if top else 0
            tables.append({"question": question, "rows": rows})
        votes = []
        for document in documents:
            answers = []
            for question in questions:
                value = document.answers.get(question["question_id"])
                if question["type"] == "choice":
                    value = ", ".join(choice_labels(question, value))
                elif question["type"] in DOCUMENT_FILE_QUESTION_TYPES:
                    continue
                if value in (None, "", []):
                    continue
                answers.append(
                    {
                        "title": question["title"],
                        "value": value,
                        "html": question["type"] == "input",
                    }
                )
            votes.append({"team": document.portal.team, "answers": answers})
        ctx.update(
            {
                "tournament": self.tournament,
                "config": config,
                "tables": tables,
                "votes": votes,
                "voted": len(documents),
                "reached": len(reached),
                "back_url": (
                    reverse(
                        "documents:settings",
                        kwargs={
                            "slug": self.tournament.slug,
                            "abbrev": config.league.abbrev,
                            "pk": config.pk,
                        },
                    )
                    if config.league_id
                    else reverse(
                        "documents:settings_wide",
                        kwargs={"slug": self.tournament.slug, "pk": config.pk},
                    )
                ),
            }
        )
        return ctx


class ItemFilesView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, View):
    """The Cabinet picker behind the description editor's "Attach file": GET lists the item's
    scope (this league's folder, Everyone, the sport's folder) as JSON; POST uploads a file into
    one of those folders and returns it, so a host never has to leave the item page."""

    required_caps = Cap.DOCS_CONFIGURE

    def _config(self):
        return self.item_or_404()

    def _folders(self, config):
        league = config.league
        caps = self.staff.caps(league, self.capability_sport)
        can = Cap.TEAM_RESOURCES in caps
        folders = []
        if league is not None:
            folders.append(("league", f"{league.abbrev} folder", can))
        sport = league.league_type if league is not None else config.sport
        if sport:
            folders.append(("sport", f"All {League.Type(sport).label} teams", can))
        folders.append(("everyone", "Everyone", self.staff.everything))
        return folders

    @staticmethod
    def _in_folder(file, key):
        return {"league": bool(file.league_id), "sport": bool(file.sport)}.get(
            key, not file.league_id and not file.sport
        )

    def get(self, request, *args, **kwargs):
        config = self._config()
        files = list(scope_files(config).order_by("original_name"))
        return JsonResponse(
            {
                "folders": [
                    {
                        "key": key,
                        "label": label,
                        "can_upload": can and not self.tournament.is_archived,
                        "files": [
                            {"id": f.pk, "name": f.original_name, "size": f.size}
                            for f in files
                            if self._in_folder(f, key)
                        ],
                    }
                    for key, label, can in self._folders(config)
                ]
            }
        )

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        allowed = {key for key, _label, can in self._folders(config) if can}
        folder = request.POST.get("folder")
        if folder not in {key for key, _label, _can in self._folders(config)}:
            return JsonResponse({"error": "Name the folder to upload to."}, status=400)
        if folder not in allowed:
            return JsonResponse({"error": "You cannot upload to that folder."}, status=403)
        form = CabinetFileUploadForm(request.POST, request.FILES)
        if not form.is_valid():
            return JsonResponse({"error": " ".join(form.errors["file"])}, status=400)
        upload = form.cleaned_data["file"]
        row = CabinetFile.objects.create(
            tournament=self.tournament,
            league=config.league if folder == "league" else None,
            sport=(config.league.league_type if config.league_id else config.sport)
            if folder == "sport"
            else "",
            file=upload,
            original_name=upload.name,
            content_type=upload.content_type or "",
            size=upload.size,
            uploaded_by=request.user,
        )
        return JsonResponse({"id": row.pk, "name": row.original_name, "size": row.size})


class ItemDeleteView(ItemScopeMixin, CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Delete an item from its settings page, after a red confirmation that names what goes
    with it: the teams' hand-ins and their versions, and the rubric and its reviews. "Off"
    keeps the row, so deleting is never the only way to hide an item."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/delete.html"

    def _config(self):
        return self.item_or_404()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        documents = Submission.objects.filter(document=config)
        handed_in = documents.filter(submitted_at__isnull=False).count()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "scope_label": config.scope_label,
                "config": config,
                "handed_in": handed_in,
                "versions": SubmissionVersion.objects.filter(submission__document=config).count(),
                "review_blocks": ReviewBlock.objects.filter(document=config).count(),
                "cancel_url": self.item_url("settings", config),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        name = config.name
        config.delete()
        messages.success(request, f"Deleted {name} from {config.scope_label}.")
        return redirect("documents:hub", slug=self.tournament.slug)


class ItemResetView(CapabilityRequiredMixin, LeagueScopedMixin, TemplateView):
    """Reset a document to its type: a red confirmation page naming each field that goes back,
    then the POST (P-M1'). Only type-governed fields change."""

    required_caps = Cap.DOCS_CONFIGURE
    template_name = "documents/reset.html"

    def _config(self):
        config = Document.objects.filter(league=self.league, pk=self.kwargs["pk"]).first()
        if config is None or config.type_id is None:
            raise Http404
        return config

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        config = self._config()
        ctx.update(
            {
                "tournament": self.tournament,
                "league": self.league,
                "config": config,
                "fields": [TYPE_FIELDS[k] for k in type_differences(config)],
                "type_name": config.type.name,
                "cancel_url": reverse("documents:hub", kwargs={"slug": self.tournament.slug}),
            }
        )
        return ctx

    @locks_tournament
    def post(self, request, *args, **kwargs):
        config = self._config()
        changed = reset_to_type(config)
        if changed:
            messages.success(
                request, f"{config.name} is back to its type: {', '.join(changed).lower()}."
            )
        else:
            messages.info(request, f"{config.name} already matches its type.")
        return redirect("documents:hub", slug=self.tournament.slug)

"""The Documents hub and the document settings pages.

One hub for every sport: a card per league, a row per document, with the host's setup of each
document (requirement, deadline, late rule, rubric). A league has the documents its host adds;
nothing is added by itself.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.concurrency import Stale, posted_token_matches, snapshot_token
from core.ids import parse_pk
from core.models import League
from core.roles import Cap
from core.scopes import leagues_for
from core.sports import DOCUMENTS_LIST
from core.web.post_actions import PostActions
from core.web.saved_filters import ONCE_PARAM
from core.web.sport_pages import SportPagesMixin
from documents import todo
from documents.deadlines import (
    AOE_VALUE,
    deadline_date,
    deadline_html,
    deadline_text,
    is_zone,
    local_deadline,
    stored_zone,
    zone_groups,
    zone_tz,
)
from documents.models import Document, Reviewer, Submission
from documents.nav import DOCUMENTS_TABS
from documents.scoring import document_max_points
from documents.types import templates_for_league, type_differences


class DocumentsTabMixin(SportPagesMixin):
    """The capability and the tab bar every tab of the Documents area shares."""

    required_caps = Cap.DOCS_CONFIGURE
    tabs = DOCUMENTS_TABS
    active_tab = "items"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["can_mail"] = self.staff.everything or any(
            Cap.MAIL_SEND in self.staff.caps(league) for league in self.leagues()
        )
        return ctx


def _requirement_token(config) -> str:
    """The requirement of a row as the hub shows it (``core.concurrency``)."""
    return snapshot_token(config, config.requirement)


def _deadline_token(row) -> str:
    """The deadline the hub shows of a document, or of a league's new documents."""
    if isinstance(row, League):
        return snapshot_token(row, [row.document_deadline, row.document_deadline_zone])
    return snapshot_token(row, [row.default_deadline, row.deadline_zone])


def _bar_field(row) -> str:
    """The name of the hidden input that carries ``row``'s token with the deadline bar."""
    return f"token-{'default' if isinstance(row, League) else 'item'}-{row.pk}"


def _save_default(league, deadline, zone):
    league.document_deadline = deadline
    league.document_deadline_zone = zone
    league.save(update_fields=["document_deadline", "document_deadline_zone"])


class DocumentsHubView(TournamentLockedPostMixin, PostActions, DocumentsTabMixin, TemplateView):
    """The Documents tab: one card per league with its documents as rows, its prompts and its
    message strip, and the deadline bar that sets one deadline on the ticked rows.
    ``?sport=`` narrows it to one sport's leagues."""

    template_name = "documents/hub.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        every_league = self.leagues()
        spec, state = self.saved_filter(DOCUMENTS_LIST, league=self.clean_leagues)
        picked = {league.pk for league in state.values.get("league", [])}
        leagues = [lg for lg in every_league if not picked or lg.pk in picked]
        configs_by_league = {}
        with_type = Document.objects.select_related("type").prefetch_related(
            "review_blocks__questions"
        )
        for c in with_type.filter(league__in=leagues):
            configs_by_league.setdefault(c.league_id, []).append(c)
        every = [c for configs in configs_by_league.values() for c in configs]

        def per_document(qs):
            """``{document pk: n}`` of the submissions in ``qs``."""
            return dict(qs.values_list("document").annotate(n=Count("pk", distinct=True)))

        mine = Submission.objects.filter(document__in=every)
        handed_in = per_document(mine.filter(submitted_at__isnull=False))
        late = per_document(mine.filter(late=True))
        kept_on_time = per_document(mine.filter(late=True, versions__late=False))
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

        type_values = {}

        def cell_of(config):
            scored_no_rubric = (
                config.is_on
                and config.counts_toward_ranking
                and not config.is_unscored
                and not config.review_blocks.all()
            )
            return {
                "config": config,
                "handed_in": handed_in.get(config.pk, 0),
                "late": late.get(config.pk, 0),
                "on_time_kept": kept_on_time.get(config.pk, 0),
                "changed": bool(type_differences(config, type_values)),
                "custom": config.type_id is None,
                "requirement_token": _requirement_token(config),
                "deadline_token": _deadline_token(config),
                "deadline_date": deadline_date(config, self.tournament),
                "no_deadline": config.is_on and not config.default_deadline,
                "rubric_missing": scored_no_rubric,
                "max_points": document_max_points(config) or None,
            }

        needs = todo.load_for(lg.pk for lg in leagues)
        rows = []
        for league in leagues:
            configs = configs_by_league.get(league.pk, [])
            cells = [cell_of(c) for c in configs]
            on = [c for c in configs if c.is_on]
            if cells:
                prompts = [
                    f["title"]
                    for f in todo.findings(league, needs[league.pk], self.tournament.slug)
                ]
            else:
                prompts = ["No documents yet"]
            rows.append(
                {
                    "league": league,
                    "cells": cells,
                    "default_token": _deadline_token(league),
                    "default_label": deadline_html(
                        league.document_deadline, league.document_deadline_zone, self.tournament
                    ),
                    "type_choices": [
                        ("", "An empty document"),
                        *((t.pk, f"From template: {t.name}") for t in templates_for_league(league)),
                    ],
                    "team_count": teams.get(league.pk, 0),
                    "mail": bool(on),
                    "prompts": prompts,
                    "done": bool(on) and not prompts,
                    "item_count": len(on),
                    "reviewer_count": reviewers.get(league.pk, 0),
                    "handed_in": sum(cell["handed_in"] for cell in cells),
                }
            )
        ctx.update(
            {
                "rows": rows,
                "zone_choices": zone_groups(self.tournament),
                "zone_default": AOE_VALUE,
                "requirements": Document.Requirement.choices,
                "has_leagues": bool(leagues),
                **self.filter_bar(
                    spec, state, shown=len(leagues), total=len(every_league), noun="league"
                ),
            }
        )
        return ctx

    def _back(self):
        """The hub as the posting page showed it: its sport and a one-off league filter."""
        url = self.url("documents:hub")
        get = self.request.GET
        query = urlencode(
            [(key, value) for key in ("sport", "league", ONCE_PARAM) for value in get.getlist(key)]
        )
        return redirect(f"{url}?{query}" if query else url)

    def _refused(self, rows, draft):
        """The 409 page when somebody saved one of ``rows`` (``(object, its token now, the posted
        field)``) since the hub was loaded, with the host's ``draft`` (label -> text); else
        ``None``."""
        post = self.request.POST
        changed = [row for row, token, name in rows if not posted_token_matches(token, post, name)]
        if not changed:
            return None
        context = {"error": str(Stale(*changed)), "settings": draft}
        return render(self.request, "crud/conflict.html", context, status=409)

    def _scoped_items(self):
        """The documents of the leagues the caller configures."""
        return Document.objects.filter(
            league__in=leagues_for(self.request.user, self.tournament, Cap.DOCS_CONFIGURE),
            tournament=self.tournament,
        ).select_related("league")

    def _item(self, pk):
        """The document ``pk``, when the caller configures its league."""
        return self._scoped_items().filter(pk=parse_pk(pk) or 0).first()

    def do_set_requirement(self, request):
        config = self._item(request.POST.get("item"))
        value = request.POST.get("requirement")
        if config is None or value not in dict(Document.Requirement.choices):
            raise Http404
        refused = self._refused(
            [(config, _requirement_token(config), "token")],
            {f"Requirement of {config.name}": Document.Requirement(value).label},
        )
        if refused:
            return refused
        config.requirement = value
        config.save(update_fields=["requirement"])
        return self._back()

    def do_set_deadline(self, request):
        """The inline date of one row: the time and zone it already has (23:59 AoE for a row
        without a deadline); a blank date clears it."""
        config = self._item(request.POST.get("item"))
        if config is None:
            raise Http404
        back = self._back()
        date_text = (request.POST.get("date") or "").strip()
        refused = self._refused(
            [(config, _deadline_token(config), "token")],
            {f"Deadline of {config.name}": date_text or "No deadline"},
        )
        if refused:
            return refused
        if not date_text:
            config.default_deadline = None
        else:
            if config.default_deadline:
                zone = config.deadline_zone
                local = timezone.localtime(config.default_deadline, zone_tz(zone, self.tournament))
                time_text = f"{local:%H:%M}"
            else:
                zone, time_text = AOE_VALUE, "23:59"
            deadline = local_deadline(date_text, time_text, zone, self.tournament)
            if deadline is None:
                messages.error(
                    request, "That date could not be read; the deadline was not changed."
                )
                return back
            config.default_deadline = deadline
            config.deadline_zone = zone
        config.save(update_fields=["default_deadline", "deadline_zone"])
        return back

    def do_clear_default(self, request):
        posted = request.POST.get("league")
        league = next((lg for lg in self.leagues() if str(lg.pk) == posted), None)
        if league is None:
            raise Http404
        refused = self._refused(
            [(league, _deadline_token(league), "token")],
            {"Default for new documents": "No deadline"},
        )
        if refused:
            return refused
        _save_default(league, None, "")
        messages.success(request, f"Cleared the default for {league.abbrev}.")
        return self._back()

    def do_bulk_deadline(self, request):
        """Apply one deadline to selected documents and league defaults. Ask before
        overwriting either, with the option to fill only missing deadlines."""
        post = request.POST
        back = self._back()
        ids = [i for i in post.getlist("items") if i.isdecimal()]
        found = self._scoped_items().in_bulk([int(i) for i in ids])
        configs = [found[int(i)] for i in ids if int(i) in found]
        selected = set(post.getlist("defaults"))
        defaults = [league for league in self.leagues() if str(league.pk) in selected]
        zone = post.get("zone") or AOE_VALUE
        if not is_zone(zone):
            messages.error(request, "Pick a time zone from the list.")
            return back
        deadline = local_deadline(post.get("date", ""), post.get("time", ""), zone, self.tournament)
        if deadline is None:
            messages.error(request, "Pick a date for the deadline first.")
            return back
        if not configs and not defaults:
            messages.error(request, "Tick a document or a league default first.")
            return back
        targets = [
            (f"{c.name} ({c.league.abbrev})", c.default_deadline, c.deadline_zone) for c in configs
        ] + [
            (f"New documents ({lg.abbrev})", lg.document_deadline, lg.document_deadline_zone)
            for lg in defaults
        ]
        saved_zone = stored_zone(zone, self.tournament)
        tokens = {_bar_field(row): _deadline_token(row) for row in [*configs, *defaults]}
        refused = self._refused(
            [(row, tokens[_bar_field(row)], _bar_field(row)) for row in [*configs, *defaults]],
            {
                "Deadline": deadline_text(deadline, saved_zone, self.tournament),
                "For": ", ".join(name for name, _old, _zone in targets),
            },
        )
        if refused:
            return refused
        replaced = [
            (name, deadline_text(old, old_zone, self.tournament))
            for name, old, old_zone in targets
            if old and (old, old_zone) != (deadline, saved_zone)
        ]
        if replaced and not post.get("confirmed"):
            return render(
                request,
                "documents/deadline_confirm.html",
                {
                    **super().get_context_data(),
                    "replaced": replaced,
                    "new": deadline_text(deadline, saved_zone, self.tournament),
                    "defaults": defaults,
                    "ids": [c.pk for c in configs],
                    "tokens": tokens,
                    "date": post.get("date"),
                    "time": post.get("time"),
                    "zone": zone,
                },
            )
        return self._apply_deadline(
            request, configs, defaults, deadline, saved_zone, keep=bool(post.get("keep_existing"))
        )

    def _apply_deadline(self, request, configs, defaults, deadline, zone, keep):
        changed = 0
        for config in configs:
            if keep and config.default_deadline:
                continue
            config.default_deadline = deadline
            config.deadline_zone = zone
            config.save(update_fields=["default_deadline", "deadline_zone"])
            changed += 1
        if configs:
            messages.success(
                request, f"Set the deadline on {changed} document{'s' if changed != 1 else ''}."
            )
        updated = []
        for league in defaults:
            if keep and league.document_deadline:
                continue
            _save_default(league, deadline, zone)
            updated.append(league.abbrev)
        if updated:
            messages.success(request, f"Set the default for new documents in {', '.join(updated)}.")
        return self._back()

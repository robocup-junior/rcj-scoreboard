"""The Documents hub and the document settings pages.

One hub for every sport: a card per league, a row per document, with the host's setup of each
document (requirement, hand-in mode, deadline, late rule, rubric). A league has the documents its host adds; nothing is added by itself.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db.models import Count
from django.http import Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import TemplateView

from core.archive import locks_tournament
from core.ids import parse_pk
from core.mixins import CapabilityRequiredMixin
from core.models import League, tournament_tz
from core.roles import Cap
from core.scopes import leagues_for
from core.sports import DOCUMENTS_LIST
from core.web.nav import append_next
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    ONCE_PARAM,
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
    sport_key,
)
from core.web.ui import tab_items
from documents import todo
from documents.deadlines import (
    AOE_CHOICE,
    AOE_VALUE,
    deadline_date,
    deadline_text,
    is_zone,
    local_deadline,
    stored_zone,
    tournament_zone_choice,
    zone_regions,
    zone_tz,
)
from documents.forms import name_taken
from documents.models import Document, Reviewer, Submission
from documents.nav import DOCUMENTS_TABS
from documents.scoring import document_max_points
from documents.tabs import settings_path
from documents.types import add_document, templates_for_league, type_differences


def hand_in_text(config) -> str:
    """``File · pdf, png · 20 MB``: how an item is handed in, in one line."""
    parts = [config.get_hand_in_display()]
    if config.hand_in == Document.HandIn.FILE:
        if config.file_formats:
            parts.append(", ".join(config.file_formats))
        if config.max_file_mb:
            parts.append(f"{config.max_file_mb} MB")
    return " \u00b7 ".join(parts)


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
        ``all_sports``); looked up once per request."""
        cache = self.__dict__.setdefault("_leagues", {})
        if all_sports not in cache:
            sport = None if all_sports else self.sport or None
            cache[all_sports] = list(
                leagues_for(self.request.user, self.tournament, Cap.DOCS_CONFIGURE, sport).order_by(
                    "order", "name"
                )
            )
        return cache[all_sports]

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["tabs"] = tab_items(
            self.request,
            DOCUMENTS_TABS,
            self.active_tab,
            keep=("sport",),
            slug=self.tournament.slug,
        )
        ctx["tournament"] = self.tournament
        ctx["sport"] = self.sport
        ctx["can_mail"] = self.staff.everything or any(
            Cap.MAIL_SEND in self.staff.caps(league) for league in self.leagues()
        )
        return ctx


class DocumentsHubView(DocumentsTabMixin, TemplateView):
    """The Documents tab: one card per league with its documents as rows, its prompts and its
    message strip, and the deadline bar that sets one deadline on the ticked rows.
    ``?sport=`` narrows it to one sport's leagues."""

    template_name = "documents/hub.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        every_league = self.leagues()
        spec = FilterSpec(
            key=sport_key(DOCUMENTS_LIST, self.sport),
            fields={
                "league": leagues_cleaner(self.tournament, within=[lg.pk for lg in every_league])
            },
            multi=frozenset({"league"}),
            carry=("sport",),
        )
        state = resolve_filters(self.request, self.tournament, spec)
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
                "hand_in_text": hand_in_text(config),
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
                    "types": list(templates_for_league(league)),
                    "team_count": teams.get(league.pk, 0),
                    "mail": bool(on),
                    "prompts": prompts,
                    "done": bool(on) and not prompts,
                    "item_count": len(on),
                    "reviewer_count": reviewers.get(league.pk, 0),
                    "handed_in": sum(cell["handed_in"] for cell in cells),
                }
            )
        own_zone = tournament_tz(self.tournament).key
        ctx.update(
            {
                "rows": rows,
                "zones": [AOE_CHOICE, tournament_zone_choice(self.tournament)],
                "zone_groups": zone_regions(skip=own_zone),
                "zone_default": AOE_VALUE,
                "requirements": Document.Requirement.choices,
                "has_leagues": bool(leagues),
                "league_groups": league_filter_groups(every_league),
                "selected_leagues": sorted(picked),
                **filter_bar_context(
                    spec, state, shown=len(leagues), total=len(every_league), noun="league"
                ),
            }
        )
        return ctx

    def _hub_url(self):
        """The hub as the posting page showed it: its sport and a one-off league filter."""
        url = reverse("documents:hub", kwargs={"slug": self.tournament.slug})
        get = self.request.GET
        query = urlencode(
            [(key, value) for key in ("sport", "league", ONCE_PARAM) for value in get.getlist(key)]
        )
        return f"{url}?{query}" if query else url

    def _back(self):
        return redirect(self._hub_url())

    @locks_tournament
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
        raise Http404

    def _scoped_items(self):
        """The documents of the leagues the caller configures."""
        return Document.objects.filter(
            league__in=leagues_for(self.request.user, self.tournament, Cap.DOCS_CONFIGURE),
            tournament=self.tournament,
        ).select_related("league")

    def _item(self, pk):
        """The document ``pk``, when the caller configures its league."""
        return self._scoped_items().filter(pk=parse_pk(pk) or 0).first()

    def _set_requirement(self, request):
        config = self._item(request.POST.get("item"))
        value = request.POST.get("requirement")
        if config is None or value not in dict(Document.Requirement.choices):
            raise Http404
        config.requirement = value
        config.save(update_fields=["requirement"])
        return self._back()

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

    def _bulk_deadline(self, request):
        """The bar's button: one deadline on the ticked rows. Rows that already have another
        deadline are listed on a red confirmation first; its tick "Keep rows that already have
        a deadline" leaves them alone."""
        post = request.POST
        back = self._back()
        ids = [i for i in post.getlist("items") if i.isdecimal()]
        found = self._scoped_items().in_bulk([int(i) for i in ids])
        configs = [found[int(i)] for i in ids if int(i) in found]
        zone = post.get("zone") or AOE_VALUE
        if not is_zone(zone):
            messages.error(request, "Pick a time zone from the list.")
            return back
        deadline = local_deadline(post.get("date", ""), post.get("time", ""), zone, self.tournament)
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
                    "tabs": tab_items(
                        request,
                        DOCUMENTS_TABS,
                        "items",
                        keep=("sport",),
                        slug=self.tournament.slug,
                    ),
                    "sport": self.sport,
                    "replaced": [
                        {
                            "config": c,
                            "old": deadline_text(
                                c.default_deadline, c.deadline_zone, self.tournament
                            ),
                            "new": deadline_text(
                                deadline, stored_zone(zone, self.tournament), self.tournament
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

    def _apply_deadline(self, request, configs, deadline, zone, keep):
        changed = 0
        for config in configs:
            if keep and config.default_deadline:
                continue
            config.default_deadline = deadline
            config.deadline_zone = stored_zone(zone, self.tournament)
            config.save(update_fields=["default_deadline", "deadline_zone"])
            changed += 1
        messages.success(
            request, f"Set the deadline on {changed} document{'s' if changed != 1 else ''}."
        )
        return self._back()

    def _add_item(self, request):
        """ "Add document": from one of the tournament's templates (named after it, no name
        needed), or an empty document with a name, to one league."""
        target = request.POST.get("league")
        league = next((lg for lg in self.leagues(all_sports=True) if str(lg.pk) == target), None)
        if league is None:
            raise Http404
        offered = templates_for_league(league)
        raw = request.POST.get("type") or ""
        doc_type = offered.filter(pk=parse_pk(raw)).first() if parse_pk(raw) else None
        if raw and doc_type is None:
            raise Http404  # a type that is not on offer
        name = (request.POST.get("name") or "").strip()
        if doc_type is None and not name:
            messages.error(request, "Give the new document a name.")
            return self._back()
        if name and name_taken(league, name):
            messages.error(request, f"{league.abbrev} already has a document called {name}.")
            return self._back()
        config = add_document(league, doc_type, name or None)
        messages.success(request, f"Added {config.name} to {league.abbrev}.")
        hub = self._hub_url()
        if doc_type is not None:
            return redirect(f"{hub}#league-{league.pk}")
        # An empty document opens its editor; Save returns to the hub.
        return redirect(
            append_next(settings_path(self.tournament, config), f"{hub}#league-{league.pk}")
        )

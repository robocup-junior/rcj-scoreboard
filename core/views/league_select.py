"""Catalog league picker view and league-usage queries (split from ``core.views.league``)."""

from dataclasses import dataclass

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, OuterRef, Q
from django.shortcuts import redirect
from django.utils.translation import gettext as _
from django.utils.translation import ngettext_lazy
from django.views.generic import TemplateView

from core.archive import lock_tournament
from core.forms.league import CatalogLeaguePicker
from core.league_catalog import BY_KEY, CATALOG, CatalogLeague, catalog_entry_by_name
from core.mixins import CapabilityRequiredMixin
from core.models import League
from core.roles import Cap
from core.setup import setup_templates, wizard
from core.setup.leagues import create_catalog_leagues
from core.sports import SPORTS_BY_KEY
from soccer.models import Match


@dataclass
class _PickerRow:
    """One catalog league on the picker, with the tournament's matching league if any."""

    entry: CatalogLeague
    league: League | None = None
    # Why the box cannot be changed: the league is in use, or its name is taken.
    blocked: str = ""
    checked: bool = False

    @property
    def disabled(self) -> bool:
        return not self.entry.selectable or bool(self.blocked)

    @property
    def addable(self) -> bool:
        """Whether Add league may create this catalog league: selectable, not there, name free."""
        return self.entry.selectable and self.league is None and not self.blocked

    @property
    def note(self) -> str:
        """Why the box is locked, shown under it."""
        if self.league is not None and not self.entry.selectable:
            return _("Edit or delete this league in the list of leagues.")
        return self.blocked

    @property
    def also_called(self) -> str:
        """Other names for this league, shown beside the catalog name (never matched)."""
        return ", ".join(self.entry.also_called)

    @property
    def abbrev(self) -> str:
        return self.league.abbrev if self.league else self.entry.abbrev

    @property
    def name(self) -> str:
        return self.league.name if self.league else self.entry.name


#: What makes a league "in use": (annotated count, its words).
_USES = [
    ("team_count", ngettext_lazy("%(count)s team", "%(count)s teams", "count")),
    (
        "entry_count",
        ngettext_lazy("%(count)s team in a stage", "%(count)s teams in a stage", "count"),
    ),
    ("match_count", ngettext_lazy("%(count)s match", "%(count)s matches", "count")),
    ("run_count", ngettext_lazy("%(count)s Rescue run", "%(count)s Rescue runs", "count")),
    ("map_count", ngettext_lazy("%(count)s Rescue map", "%(count)s Rescue maps", "count")),
]


def _in_use(league) -> str:
    """Why unticking ``league`` must not delete it ("" when nothing hangs off it).

    Only data counts: teams, stage entries, matches played or set up, Rescue runs and
    designed Rescue maps. Stages that were provisioned or planned but hold none of those
    do not, and go with the league.
    """
    parts = [words % {"count": n} for name, words in _USES if (n := getattr(league, name))]
    return _("In use: %(what)s.") % {"what": ", ".join(parts)} if parts else ""


#: What a wizard or hand-built league can carry besides data: (accessor, its words).
_SETUP_PARTS = [
    ("stages", ngettext_lazy("%(count)s stage", "%(count)s stages", "count")),
    ("fields", ngettext_lazy("%(count)s field", "%(count)s fields", "count")),
    (
        "referee_eligibilities",
        ngettext_lazy("%(count)s referee eligibility", "%(count)s referee eligibilities", "count"),
    ),
    (
        "schedule_overrides",
        ngettext_lazy("%(count)s schedule override", "%(count)s schedule overrides", "count"),
    ),
    ("roles", ngettext_lazy("%(count)s role", "%(count)s roles", "count")),
    ("team_events", ngettext_lazy("%(count)s calendar item", "%(count)s calendar items", "count")),
    ("documents", ngettext_lazy("%(count)s document", "%(count)s documents", "count")),
    ("cabinet_files", ngettext_lazy("%(count)s cabinet file", "%(count)s cabinet files", "count")),
]


def _setup_summary(league) -> list[str]:
    """What unticking ``league`` would take with it besides data, e.g. ``["3 stages"]`` (V5-4)."""
    parts = []
    for accessor, words in _SETUP_PARTS:
        if accessor == "stages" and league.league_type == League.Type.RESCUE:
            continue  # the two stages every Rescue league is provisioned with
        related = getattr(league, accessor, None)
        if related is None:
            continue
        n = related.count() if hasattr(related, "count") else 1
        if n:
            parts.append(words % {"count": n})
    return parts


def _with_usage(leagues):
    """Annotate what makes a league "in use" (see ``_in_use``)."""
    # A bracket planned ahead has match rows with no team in them: not data yet.
    planned = Q(
        stages__matches__status=Match.Status.SCHEDULED,
        stages__matches__is_bye=False,
        stages__matches__home_team__isnull=True,
        stages__matches__away_team__isnull=True,
    )

    # Use one subquery per count. A single join would pair each team with
    # every stage entry and match on each dashboard visit.
    def count_rows(path, *, where=None):
        league = League.objects.filter(pk=OuterRef("pk")).values("pk")
        return league.annotate(total=Count(path, filter=where)).values("total")

    return leagues.annotate(
        team_count=count_rows("teams"),
        entry_count=count_rows("stages__entries"),
        match_count=count_rows("stages__matches", where=~planned),
        run_count=count_rows("stages__rescue_runs"),
        map_count=count_rows("stages__rescue_maps"),
    )


def managed_leagues(tournament):
    """The rows of the Choose leagues page's list, with why Delete is off for a league in use."""
    leagues = _with_usage(tournament.leagues.order_by("order", "name"))
    rows = list(leagues.annotate(stage_count=Count("stages", distinct=True)))
    for league in rows:
        league.sport = SPORTS_BY_KEY.get(league.league_type)
        league.in_use = _in_use(league)
    return rows


def _picker_rows(tournament, ticked=None) -> tuple[list[_PickerRow], list[League]]:
    """Catalog rows plus the tournament's leagues that match no catalog entry.

    A league matches an entry by its ``catalog_key``, or failing that by its name or a
    retired name (ignoring case, see ``core.league_catalog``), or last by the entry's
    code, so a hand-made "Soccer Open" still counts as Soccer Vision.
    ``ticked`` (submitted abbrevs) overrides the stored state of free rows.
    """
    leagues = list(_with_usage(tournament.leagues.all()).order_by("order", "name"))
    by_abbrev = {league.abbrev.upper(): league for league in leagues}
    by_name = {league.name.casefold(): league for league in leagues}
    # Rescue, OnStage, Soccer: the order disciplines are listed in everywhere (2026-11-04).
    rank = {"rescue": 0, "onstage": 1, "soccer": 2}
    rows = [
        _PickerRow(entry)
        for entry in sorted(CATALOG, key=lambda e: rank.get(e.league_type, len(rank)))
    ]
    claimed = set()
    # Strongest evidence first, so a weaker match of an earlier entry cannot steal a league.
    by_key = {league.catalog_key: league for league in leagues if league.catalog_key}
    matchers = (
        lambda row: by_key.get(row.entry.key),
        lambda row: next(
            (
                league
                for league in leagues
                if catalog_entry_by_name(league.name, league.league_type) is row.entry
            ),
            None,
        ),
        lambda row: by_abbrev.get(row.entry.abbrev),
    )
    for match in matchers:
        for row in rows:
            league = match(row)
            if row.league is None and league is not None and league.pk not in claimed:
                row.league = league
                claimed.add(league.pk)
    for row in rows:
        if row.league is not None:
            row.blocked = _in_use(row.league)
        else:
            taken = by_abbrev.get(row.entry.abbrev) or by_name.get(row.entry.name.casefold())
            if taken is not None:
                row.blocked = _("%(code)s (%(name)s) already uses this name or abbrev.") % {
                    "code": taken.abbrev,
                    "name": taken.name,
                }
        row.checked = row.league is not None
        if ticked is not None and not row.disabled:
            row.checked = row.entry.abbrev in ticked
    custom = [league for league in leagues if league.pk not in claimed]
    return rows, custom


class LeagueSelectView(CapabilityRequiredMixin, TemplateView):
    """The tournament's leagues (reorder, edit, delete, add) and the catalog picker; in the setup
    wizard's Leagues step the picker and the own leagues only. Tick leagues to create them and
    untick unused leagues to remove them.

    Disabled rows (other apps, leagues in use, taken names) never change, so a
    tampered POST for them is ignored.

    Disabled boxes are never posted, so the form also posts the pks of the
    leagues it showed (``shown``) and of those whose box was enabled
    (``removable``). Only a removable league missing from the ticks is
    deleted: one locked when the page loaded, or added since, is kept.
    """

    required_caps = Cap.TOURNAMENT_LEAGUES_MANAGE
    template_name = "league/select.html"

    def _template_ticks(self) -> set[str] | None:
        """In the wizard, a tournament without leagues starts with its template's leagues
        ticked (the four Soccer leagues in the standard one). Nothing is made until it is saved."""
        t = self.tournament
        if not wizard.on_step(self.request, t, "leagues") or t.leagues.exists():
            return None
        template = setup_templates.load(t.setup_template)
        if template is None:
            return None
        return {
            BY_KEY[key].abbrev
            for key in template.preticked
            if key in BY_KEY and BY_KEY[key].selectable
        } or None

    def _template_label(self) -> str:
        template = setup_templates.load(self.tournament.setup_template)
        return template.label if template else ""

    def get_context_data(self, ticked=None, errors=(), **kwargs):
        preticked = self._template_ticks() if ticked is None else None
        rows, custom = _picker_rows(self.tournament, ticked if preticked is None else preticked)
        picker = CatalogLeaguePicker(
            choices=[(row.entry.abbrev, row) for row in rows], label=_("Leagues")
        )
        wizard_mode = wizard.on_step(self.request, self.tournament, "leagues")
        manage = not self.tournament.is_archived
        leagues = managed_leagues(self.tournament)
        own = {league.pk for league in custom}
        for league in leagues:
            league.custom = league.pk in own
        if wizard_mode:
            # The picker changes the catalog leagues it can tick; the rest are managed here.
            locked = {row.league.pk for row in rows if row.league and not row.entry.selectable}
            leagues = [league for league in leagues if league.custom or league.pk in locked]
        return super().get_context_data(
            rows=rows,
            leagues=leagues,
            manage_leagues=manage,
            custom_leagues=custom,
            league_picker=picker.render(
                "leagues", [row.entry.abbrev for row in rows if row.checked]
            ),
            errors=list(errors),
            wizard_mode=wizard_mode,
            wizard_preticked=bool(preticked),
            template_label=self._template_label() if preticked else "",
            **kwargs,
        )

    def post(self, request, *args, **kwargs):
        ticked = set(request.POST.getlist("leagues"))
        shown = set(request.POST.getlist("shown"))
        removable = set(request.POST.getlist("removable"))
        confirm = []
        try:
            with transaction.atomic():
                lock_tournament(self.tournament.pk)
                rows = [row for row in _picker_rows(self.tournament)[0] if row.entry.selectable]
                errors = [
                    _("Can't add %(name)s: %(reason)s")
                    % {"name": row.entry.name, "reason": row.blocked}
                    for row in rows
                    if row.entry.abbrev in ticked and row.league is None and row.blocked
                ]
                if not errors:
                    if request.POST.get("confirm_removal") != "1":
                        confirm = self._removal_to_confirm(rows, ticked, shown, removable)
                    if not confirm:
                        removed, kept, unseen = self._delete_unticked(
                            rows, ticked, shown, removable
                        )
                        added = self._create_ticked(rows, ticked)
        except IntegrityError:
            errors = [_("Another change to these leagues just happened. Check them and try again.")]
        if errors:
            return self.render_to_response(self.get_context_data(ticked=ticked, errors=errors))
        if confirm:
            return self.render_to_response(
                self.get_context_data(ticked=ticked, removal_confirm=confirm)
            )
        changes = [
            text % {"names": ", ".join(abbrevs)}
            for text, abbrevs in (
                (_("Added %(names)s."), added),
                (_("Removed %(names)s."), removed),
            )
            if abbrevs
        ]
        if changes:
            messages.success(request, " ".join(changes))
        warnings = [
            text % {"names": ", ".join(abbrevs)}
            for text, abbrevs in (
                (_("Kept %(names)s: in use since the page loaded."), kept),
                (_("Kept %(names)s: added since the page loaded."), unseen),
            )
            if abbrevs
        ]
        for warning in warnings:
            messages.warning(request, warning)
        if not changes and not warnings:
            messages.info(request, _("No changes to the leagues."))
        if wizard.on_step(request, self.tournament, "leagues"):
            # In the wizard, saving goes on: to the settings of the first ticked league.
            return redirect(wizard.page_url(self.tournament, wizard.advance(self.tournament)))
        return redirect("tournament:league_select", slug=self.tournament.slug)

    def _removal_to_confirm(self, rows, ticked, shown, removable):
        """The unticked leagues that carry setup (stages, eligibilities, ...) and would be
        deleted: ``[(league, [what goes, ...]), ...]``. They need the host's confirmation."""
        out = []
        for row in rows:
            league = row.league
            if (
                league is None
                or row.entry.abbrev in ticked
                or str(league.pk) not in shown
                or str(league.pk) not in removable
                or row.blocked
            ):
                continue
            parts = _setup_summary(league)
            if parts:
                out.append((league, parts))
        return out

    def _delete_unticked(self, rows, ticked, shown, removable):
        """Delete the leagues the host unticked.

        Returns the abbrevs removed, kept because they are in use, and kept
        because the page never showed them (created since it loaded).
        """
        removed, kept, unseen = [], [], []
        for row in rows:
            if row.league is None or row.entry.abbrev in ticked:
                continue
            pk = str(row.league.pk)
            if pk not in shown:
                unseen.append(row.league.abbrev)
                continue
            # A box locked when the page loaded could not be unticked.
            if pk not in removable:
                continue
            if row.blocked:
                kept.append(row.league.abbrev)
                continue
            # Lock the row, then recount: as in LeagueDeleteView, a team added
            # since the counts were read must stop the delete.
            if not list(League.objects.select_for_update().filter(pk=row.league.pk)):
                continue
            league = _with_usage(League.objects.filter(pk=row.league.pk)).get()
            if _in_use(league):
                kept.append(league.abbrev)
            else:
                league.delete()
                removed.append(league.abbrev)
        return removed, kept, unseen

    def _create_ticked(self, rows, ticked) -> list[str]:
        """Append newly ticked leagues after the existing ones, in catalog order."""
        new = [row.entry for row in rows if row.league is None and row.entry.abbrev in ticked]
        create_catalog_leagues(self.tournament, new)
        return [entry.abbrev for entry in new]

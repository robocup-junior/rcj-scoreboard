"""Team roster and CRUD views. Reads are public-or-member; mutations need ``league.configure``."""

import zoneinfo
from functools import cached_property

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Q, prefetch_related_objects
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext, pgettext_lazy
from django.views.generic import ListView, TemplateView, View
from django.views.generic.edit import CreateView, UpdateView

from core.affiliation import region_name
from core.archive import lock_tournament
from core.concurrency import FORM_STALE, posted_token_matches
from core.forms.team import TeamContactFormSet, TeamEditForm, TeamForm, TeamWithdrawForm
from core.mixins import (
    CapabilityRequiredMixin,
    LeagueScopedMixin,
    PublicOrMemberMixin,
    TournamentLockedPostMixin,
)
from core.models import League, ReminderRule, Team, TeamFollow, tournament_tz
from core.notifications import reminders
from core.notifications.audience import follows_on
from core.regions import REGIONS
from core.roles import Cap
from core.teams import contact_kinds
from core.teams.schedule import team_schedule
from core.teams.withdrawal import consequences, withdraw_from_tournament
from core.views.badges import badge_context, team_badges
from core.web.crud import ConfirmDeleteView, FormPageMixin, UniqueRaceMixin
from core.web.nav import NextUrlMixin, append_next
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    resolve_filters,
)
from documents.portal import can_view_as_team_cached
from inspection.service import team_inspection_statuses
from soccer.models import Match
from soccer.referees.assignments import (
    AffiliationNeedsConfirmation,
    conflicted_assignments,
    settle_affiliation_conflicts,
)


def _load_roster_contacts(tournament, teams) -> None:
    if not teams:
        return
    prefetch_related_objects(teams, "contacts")
    contact_kinds.attach_names(
        tournament, (contact for team in teams for contact in team.contacts.all())
    )


class TeamListView(PublicOrMemberMixin, LeagueScopedMixin, ListView):
    """The template hides mentor / member names (minors' PII) unless ``teams.pii.view`` is held."""

    template_name = "team/list.html"
    context_object_name = "teams"

    def get_queryset(self):
        return self.league.teams.all()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        first = ctx["teams"][0] if ctx["teams"] else None
        ctx["can_view_as"] = bool(first) and can_view_as_team_cached(
            self.request, first, self.tournament
        )
        if Cap.TEAMS_PII_VIEW in ctx["caps"]:
            _load_roster_contacts(self.tournament, ctx["teams"])
        return ctx


INSPECTION_LABELS = {
    "ok": pgettext_lazy("inspection", "Passed"),
    "failed": pgettext_lazy("inspection", "Failed"),
    "conditional": pgettext_lazy("inspection", "Conditional (open)"),
    "missing": pgettext_lazy("inspection", "Not inspected yet"),
    "pregame": pgettext_lazy("inspection", "Inspection before each match"),
    "not_ok": pgettext_lazy("inspection", "Not passed today"),
}


class TournamentTeamListView(PublicOrMemberMixin, TemplateView):
    """Tournament-wide roster grouped by league, narrowed by the saved filter bar.

    Staff rights are per league.
    """

    template_name = "team/list_all.html"

    def wants_badges(self) -> bool:
        """The badge preview (``?badges=1``) in place of the list."""
        return self.request.GET.get("badges") == "1"

    @cached_property
    def affiliation_league_ids(self) -> set[int]:
        """The leagues whose teams' regions this user may see (they are not public)."""
        return {
            league.pk
            for league in self.tournament.leagues.all()
            if Cap.TEAMS_AFFILIATION_VIEW in self.staff.caps(league)
        }

    @cached_property
    def region_slugs(self) -> list[str]:
        """The regions the teams in ``affiliation_league_ids`` carry, in the fixed region order."""
        used = {
            slug
            for regions in Team.objects.filter(
                league_id__in=self.affiliation_league_ids
            ).values_list("regions", flat=True)
            for slug in regions
        }
        return [slug for slug in REGIONS if slug in used]

    def inspection_applies(self, league) -> bool:
        """The inspection filter is for inspectors, on one league with active inspection points."""
        return (
            league is not None
            and hasattr(league, "inspection_setup")
            and league.inspection_setup.mode is not None
            and Cap.INSPECTION_RECORD in self.staff.caps(league)
        )

    @cached_property
    def filter_spec(self) -> FilterSpec:
        # Fields clean in order: ``inspection`` only counts for the league ``league`` just
        # cleaned, so it must stay after it. The spec is built per request, so ``chosen``
        # starts empty each time.
        chosen = {}
        league_clean = leagues_cleaner(self.tournament)

        def league(raw):
            chosen["league"] = league_clean(raw)
            return chosen["league"]

        def region(raw):
            return raw if raw in self.region_slugs else None

        def inspection(raw):
            picked = chosen.get("league") or []
            applies = self.inspection_applies(picked[0] if len(picked) == 1 else None)
            return raw if applies and raw in INSPECTION_LABELS else None

        return FilterSpec(
            key="teams",
            fields={
                "league": league,
                "q": clean_text,
                "region": region,
                "inspection": inspection,
            },
            multi=frozenset({"league"}),
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        state = resolve_filters(self.request, self.tournament, self.filter_spec)
        values = state.values
        all_teams = Team.objects.filter(league__tournament=self.tournament)
        teams = all_teams.select_related("league").order_by(
            "league__order", "league__abbrev", "name", "id"
        )
        if "league" in values:
            teams = teams.filter(league__in=values["league"])
        if "q" in values:
            teams = teams.filter(name__icontains=values["q"])
        teams = list(teams)
        if "region" in values:
            teams = [
                t
                for t in teams
                if t.league_id in self.affiliation_league_ids and values["region"] in t.regions
            ]

        # The inspection control and column exist only where the filter applies.
        # The inspection filter and column need exactly one league.
        picked = values["league"][0] if len(values.get("league", ())) == 1 else None
        show_inspection = self.inspection_applies(picked)
        if show_inspection:
            tz = zoneinfo.ZoneInfo(self.tournament.timezone)
            today = timezone.now().astimezone(tz).date()
            profile = picked.inspection_setup
            pairs = {(t.pk, today) for t in teams}
            raw = team_inspection_statuses(pairs, {t.pk: profile for t in teams}) if pairs else {}
            statuses = {team_id: status for (team_id, _), status in raw.items()}
            wanted = values.get("inspection")
            if wanted:
                accepted = {"not_ok": {"failed", "missing", "conditional", "pregame"}}.get(
                    wanted, {wanted}
                )
                teams = [t for t in teams if statuses[t.pk] in accepted]
            for team in teams:
                team.inspection_status = statuses[team.pk]

        groups: dict = {}
        for team in teams:
            groups.setdefault(team.league, []).append(team)
        # An empty league sits next to the filled ones with its own New team button (TM-03),
        # unless a filter other than the league one is narrowing the list.
        addable = [
            league
            for league in self.tournament.leagues.order_by("order", "abbrev")
            if Cap.LEAGUE_CONFIGURE in self.staff.caps(league)
        ]
        if not (set(values) - {"league"}):
            for league in addable:
                if league not in groups and ("league" not in values or league in values["league"]):
                    groups[league] = []
            groups = dict(sorted(groups.items(), key=lambda kv: (kv[0].order, kv[0].abbrev)))

        teams_by_league = [
            (league, league_teams, self.staff.caps(league))
            for league, league_teams in groups.items()
        ]
        roster = [
            team
            for _, league_teams, caps in teams_by_league
            if Cap.TEAMS_PII_VIEW in caps
            for team in league_teams
        ]
        _load_roster_contacts(self.tournament, roster)
        if self.wants_badges() and Cap.TEAMS_PII_VIEW in ctx["caps"]:
            self.template_name = "badges/preview.html"
            badges = team_badges(roster, self.tournament)
            route = "tournament:team_badges_pdf"
            words = badge_context(self, badges, _("Teams"), route, self.request.GET)
            return {**ctx, **words}
        total = all_teams.count()
        region_names = {slug: region_name(slug) for slug in self.region_slugs}
        ctx.update(
            filter_bar_context(
                self.filter_spec,
                state,
                shown=len(teams),
                total=total,
                noun="team",
                choices=(
                    ("region", _("Region"), region_names),
                    ("inspection", _("Inspection"), INSPECTION_LABELS),
                ),
            ),
            teams_by_league=teams_by_league,
            total_count=total,
            # The leagues whose rows carry View as team: the Actions column is only for them
            # and for league.configure.
            view_as_league_ids={
                league.pk
                for league, league_teams in groups.items()
                if league_teams
                and can_view_as_team_cached(self.request, league_teams[0], self.tournament)
            },
            leagues=self.tournament.leagues.order_by("order", "abbrev"),
            region_choices=list(region_names.items()),
            inspection_choices=list(INSPECTION_LABELS.items()),
            show_inspection=show_inspection,
            # The leagues this user can add a team to: the page-level New team picker.
            addable_leagues=addable,
        )
        return ctx


class _TeamMixin(CapabilityRequiredMixin, LeagueScopedMixin):
    required_caps = Cap.LEAGUE_CONFIGURE

    def get_queryset(self):
        # Scoped to the URL league so a pk from another league 404s.
        return self.league.teams.all()

    def get_success_url(self):
        return self.url("tournament:team_list")


class _TeamFormMixin(UniqueRaceMixin, NextUrlMixin, FormPageMixin, _TeamMixin):
    """``next`` (a safe URL, e.g. the filtered Teams list) is where Save and Cancel go back to."""

    form_class = TeamForm
    template_name = "team/form.html"
    integrity_error_message = gettext_lazy(
        "A team with this name or start_number already exists in this league. "
        "Try a different value."
    )

    def get_success_url(self):
        return self.get_next_url() or super().get_success_url()

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "league": self.league}

    def get_contacts(self):
        if not hasattr(self, "contact_formset"):
            data = self.request.POST if self.request.method == "POST" else None
            self.contact_formset = TeamContactFormSet(
                data=data,
                instance=self.object,
                prefix="contacts",
                form_kwargs={
                    "user": self.request.user,
                    "recorded_by": self.request.user,
                    "tournament": self.tournament,
                },
            )
        return self.contact_formset

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["contact_formset"] = self.get_contacts()
        if self.object is not None:
            ctx.update(team_reminder_context(self.object))
        return ctx

    def form_valid(self, form):
        contacts = self.get_contacts()
        if not contacts.is_valid():
            return self.form_invalid(form)
        try:
            with transaction.atomic():
                response = super().form_valid(form)
                if response.status_code != 302:
                    return response
                contacts.instance = self.object
                contacts.save()
        except IntegrityError:
            form.add_error(
                None,
                _("A team or contact with these details already exists. Reload and try again."),
            )
            return self.form_invalid(form)
        return response


def _team_match_target(team) -> reminders.Target:
    return reminders.Target(
        category=reminders.MATCH,
        discipline=team.league.league_type,
        league_id=team.league_id,
        team_id=team.pk,
    )


#: ``core.notifications.reminders.specificity`` of a team's own match rule.
_TEAM_RULE = (0, 1, 0, 0, 1)


def _team_rule(rules, team):
    return next(
        (
            r
            for r in rules
            if r.team_id == team.pk
            and r.category == reminders.MATCH
            and not r.item_key
            and r.league_id is None
            and not r.discipline
        ),
        None,
    )


#: Whose reminders a rule of a level above the team is: alone ("Back to ..."), and as the whole
#: source line, for matches and for every calendar item category.
_LEVEL_TEXTS = {
    "league": (
        gettext_lazy("the %(league)s league's"),
        gettext_lazy("These come from the %(league)s league's reminders."),
        gettext_lazy(
            "These come from the %(league)s league's reminders for every calendar item category."
        ),
    ),
    "discipline": (
        gettext_lazy("%(sport)s's"),
        gettext_lazy("These come from %(sport)s's reminders."),
        gettext_lazy("These come from %(sport)s's reminders for every calendar item category."),
    ),
    "item": (
        gettext_lazy("one match's own"),
        gettext_lazy("These come from one match's own reminders."),
        gettext_lazy("These come from one match's own reminders for every calendar item category."),
    ),
    "tournament": (
        gettext_lazy("the tournament's"),
        gettext_lazy("These come from the tournament's reminders."),
        gettext_lazy(
            "These come from the tournament's reminders for every calendar item category."
        ),
    ),
}


def _level_texts(rule, team) -> list[str]:
    """The ``_LEVEL_TEXTS`` of the rule's level; without a rule the tournament's."""
    level = reminders.level(rule) if rule else "tournament"
    names = {"league": team.league.name, "sport": team.league.get_league_type_display()}
    return [text % names for text in _LEVEL_TEXTS.get(level, _LEVEL_TEXTS["tournament"])]


def _source_line(effective, team) -> str:
    """ "These come from the tournament's reminders for any event category."""
    if effective.rule is None:
        return _("No reminders apply to this team's matches.")
    if reminders.level(effective.rule) == "team":
        return _("These are this team's own reminders.")
    _whose, for_matches, for_all = _level_texts(effective.rule, team)
    return for_matches if effective.rule.category else for_all


def _team_reminder_token(team, rules):
    target = _team_match_target(team)
    return reminders.edit_token(
        team.league.tournament, (r for r in rules if reminders.matches(r, target))
    )


def team_reminder_context(team) -> dict:
    """What the team's match-reminder form shows: its own rule, else the reminders in force
    for its matches, and the minimum from the levels above (S16, S26). The form
    (``notifications/_team_reminders.html``) is shared with the registration flow to come."""
    rules = reminders.load_rules(team.league.tournament)
    target = _team_match_target(team)
    own = _team_rule(rules, team)
    floor = reminders.minimum_above(rules, target, below=_TEAM_RULE)
    effective = reminders.effective_with_source(rules, target)
    context = {
        "reminder_own": own is not None,
        "reminder_token": _team_reminder_token(team, rules),
        "reminder_rows": reminders.rows(effective.befores),
        "reminder_source": _source_line(effective, team),
        "reminder_floor": [reminders.describe(m) for m in floor],
        "reminder_units": reminders.unit_choices(),
    }
    if own is not None:
        # What "Back to ..." puts in the place of the team's own list, and where it comes from.
        inherited = reminders.effective_with_source([r for r in rules if r is not own], target)
        context["reminder_back_label"] = _level_texts(inherited.rule, team)[0]
        context["reminder_back_text"] = (
            _("%(times)s before")
            % {"times": ", ".join(reminders.describe(m) for m in inherited.befores)}
            if inherited.befores
            else _("no reminders")
        )
        context["reminder_own_text"] = ", ".join(
            reminders.describe(m) for m in reminders.rows_minutes(own)
        )
    return context


class TeamRemindersView(TournamentLockedPostMixin, _TeamMixin, View):
    """POST: the team's own match reminders, a team rule (``action=default`` deletes it and
    the team goes back to the tournament's). The minimum from above always stays (S26)."""

    http_method_names = ["post"]

    def locked_post(self, request, *args, **kwargs):
        team = get_object_or_404(self.get_queryset(), pk=self.kwargs["pk"])
        edit = reverse(
            "tournament:team_edit",
            kwargs={"slug": self.tournament.slug, "abbrev": self.league.abbrev, "pk": team.pk},
        )
        rules = reminders.load_rules(self.tournament)
        if not posted_token_matches(_team_reminder_token(team, rules), request.POST):
            units = dict(reminders.unit_choices())
            rows = ", ".join(
                f"{value} {units.get(unit, unit)}"
                for value, unit in zip(
                    request.POST.getlist("own__value"),
                    request.POST.getlist("own__unit"),
                    strict=False,
                )
            )
            return render(
                request,
                "crud/conflict.html",
                {
                    "error": FORM_STALE,
                    "latest_url": edit,
                    "settings": {
                        _("Match reminders"): _("Use default")
                        if request.POST.get("action") == "default"
                        else rows
                    },
                },
                status=409,
            )
        own_rule = _team_rule(rules, team)
        if request.POST.get("action") == "default":
            if own_rule is not None:
                own_rule.delete()
            message = _("%(team)s uses the tournament's reminders.") % {"team": team.name}
        else:
            try:
                own = reminders.parse_rows(request.POST, "own")
                if not own:
                    raise reminders.ReminderError(
                        _("Add at least one reminder, or use the default.")
                    )
                reminders.check_lower_level(rules, _team_match_target(team), own, _TEAM_RULE)
            except reminders.ReminderError as exc:
                messages.error(request, f"{_('Nothing was saved.')} {exc}")
                return redirect(edit)
            ReminderRule.objects.update_or_create(
                tournament=self.tournament,
                category=reminders.MATCH,
                discipline="",
                league=None,
                team=team,
                item_key="",
                defaults={"reminders": reminders.as_entries(own), "set_by": request.user},
            )
            message = _("Saved the match reminders of %(team)s.") % {"team": team.name}
        messages.success(request, message)
        return redirect(edit)


class TeamCreateView(TournamentLockedPostMixin, _TeamFormMixin, CreateView):
    submit_label = gettext_lazy("Create")

    def get_form_title(self):
        return _("New team in %(league)s") % {"league": self.league.name}


class TeamUpdateView(TournamentLockedPostMixin, _TeamFormMixin, UpdateView):
    form_class = TeamEditForm

    def form_valid(self, form):
        """Saving a new organization or region may make assigned referees conflict.

        Unassigning is a referee-rights action, not a team edit: a user with referees.manage
        is asked first (under the tournament lock; the savepoint undoes the save when it has
        to ask). Anyone else saves the team, and is told which assignments now conflict, for
        a referee manager to settle. A Rescue team has no such referee flow and is saved as
        before.
        """
        if self.league.league_type == League.Type.RESCUE:
            return super().form_valid(form)
        if Cap.REFEREES_MANAGE not in self.staff.caps(self.league):
            return self.save_and_warn(form)
        try:
            with transaction.atomic():
                lock_tournament(self.league.tournament_id)
                before = conflicted_assignments(team=self.object, lock=True)
                response = super().form_valid(form)
                if response.status_code == 302:
                    settle_affiliation_conflicts(
                        before, team=self.object, confirmed=form.confirmed_matches()
                    )
                return response
        except AffiliationNeedsConfirmation as exc:
            form.ask_affiliation(exc)
            return self.render_to_response(self.get_context_data(form=form))

    def save_and_warn(self, form):
        before = conflicted_assignments(team=self.object)
        response = super().form_valid(form)
        if response.status_code == 302:
            new = set(conflicted_assignments(team=self.object)) - set(before)
            if new:
                messages.warning(
                    self.request,
                    ngettext(
                        "%(count)s assigned referee now conflicts with %(team)s. They were not "
                        "unassigned: someone who manages referees needs to review them.",
                        "%(count)s assigned referees now conflict with %(team)s. They were not "
                        "unassigned: someone who manages referees needs to review them.",
                        len(new),
                    )
                    % {"count": len(new), "team": self.object.name},
                )
        return response

    def get_form_title(self):
        return _("Edit team: %(name)s") % {"name": self.object.name}


class TeamDeleteView(NextUrlMixin, _TeamMixin, ConfirmDeleteView):
    def get_success_url(self):
        # ``next``: opened from the Teams overview, the user goes back to it, filters kept.
        return self.get_next_url() or super().get_success_url()

    def get_cancel_url(self):
        # Back to the editor, which keeps ``next`` for its Back link and its Delete link.
        return append_next(self.url("tournament:team_edit", pk=self.object.pk), self.get_next_url())

    def counts(self):
        matches = Match.objects.filter(Q(home_team=self.object) | Q(away_team=self.object))
        return self.object.stage_entries.count(), matches.count()

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        entries, matches = self.counts()
        if entries and matches:
            warning = _(
                "This team is currently in %(stages)s stage(s) and %(matches)s match(es); deletion "
                "will be blocked until its place in its stages is withdrawn and its matches are "
                "removed."
            )
        elif entries:
            warning = _(
                "This team is currently in %(stages)s stage(s); deletion will be blocked until its "
                "place in its stages is withdrawn."
            )
        elif matches:
            warning = _(
                "This team is currently in %(matches)s match(es); deletion will be blocked until "
                "its matches are removed."
            )
        else:
            warning = _("This team is in no stage and has no matches; deletion will succeed.")
        ctx.update(
            confirm_heading=_("Delete team: %(name)s") % {"name": self.object.name},
            confirm_warning=warning % {"stages": entries, "matches": matches},
            submit_label=_("Delete team"),
        )
        return ctx

    def on_protected(self):
        entries, matches = self.counts()
        if entries and matches:
            refusal = _(
                "This team cannot be deleted because it is entered in one or more stages and plays "
                "in one or more matches. Withdraw it from its stages and remove its matches first, "
                "or delete the stage."
            )
        elif entries:
            refusal = _(
                "This team cannot be deleted because it is entered in one or more stages. Withdraw "
                "it from its stages first, or delete the stage."
            )
        elif matches:
            refusal = _(
                "This team cannot be deleted because it plays in one or more matches. Remove its "
                "matches first, or delete the stage."
            )
        else:
            return super().on_protected()
        return self.refuse(refusal)


class TeamWithdrawView(TournamentLockedPostMixin, NextUrlMixin, _TeamMixin, TemplateView):
    """Withdraw a team from the whole tournament (TM-030): GET lists what changes, POST
    withdraws it from every stage once its code is typed. Like the per-stage Withdraw, nothing
    else changes: the open matches, runs and calendar items are listed for the organizer."""

    http_method_names = ["get", "post", "head", "options"]
    template_name = "team/withdraw_confirm.html"

    @cached_property
    def team(self):
        return get_object_or_404(self.get_queryset(), pk=self.kwargs["pk"])

    def back_url(self) -> str:
        """Where Cancel and the withdrawal go back to: ``next`` when the linking page sent one
        (as on Delete), else the team page."""
        return self.get_next_url() or self.url("tournament:team_edit", pk=self.team.pk)

    def get_context_data(self, form=None, **kwargs):
        ctx = super().get_context_data(**kwargs)
        team = self.team
        found = consequences(team)
        tz = tournament_tz(self.tournament)
        slug = self.tournament.slug
        ctx.update(
            page_crumb=_("Withdraw"),
            team=team,
            form=form or TeamWithdrawForm(team=team),
            changes=found,
            confirm_refused=not found.entries,
            matches=[
                {
                    "match": match,
                    "when": match.scheduled_start.astimezone(tz) if match.scheduled_start else None,
                    "url": reverse(
                        "soccer:match_edit", kwargs={"slug": slug, "number": match.number}
                    ),
                }
                for match in found.matches
            ],
            runs=[
                {"run": run, "when": run.start_time.astimezone(tz) if run.start_time else None}
                for run in found.runs
            ],
            events=[
                {
                    "event": event,
                    "when": event.starts_at.astimezone(tz),
                    "url": reverse(
                        "tournament:team_event_edit", kwargs={"slug": slug, "pk": event.pk}
                    ),
                }
                for event in found.events
            ],
            calendar_url=reverse("tournament:calendar", kwargs={"slug": slug}),
            cancel_url=self.back_url(),
        )
        return ctx

    def locked_post(self, request, *args, **kwargs):
        team = self.team
        form = TeamWithdrawForm(request.POST, team=team)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))
        entries = withdraw_from_tournament(team)
        if entries:
            stages = ", ".join(entry.stage.name for entry in entries)
            done = _("%(team)s is withdrawn from %(stages)s.")
            messages.success(request, done % {"team": team.name, "stages": stages})
        else:
            nothing = _("%(team)s is not active in any stage. Nothing changed.")
            messages.info(request, nothing % {"team": team.name})
        return redirect(self.back_url())


class TeamScheduleView(PublicOrMemberMixin, LeagueScopedMixin, TemplateView):
    template_name = "team/schedule.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        team = get_object_or_404(Team, pk=self.kwargs["team_pk"], league=self.league)
        follow_enabled = not self.tournament.is_archived and follows_on(self.tournament)
        user = self.request.user
        following = (
            follow_enabled
            and user.is_authenticated
            and bool(user.email)
            and any(
                f.active for f in TeamFollow.objects.filter(team=team, email__iexact=user.email)
            )
        )
        ctx.update(
            team=team,
            schedule=team_schedule(team, public=True),
            follow_enabled=follow_enabled,
            following=following,
        )
        return ctx

"""Home page plus tournament dashboard / create / edit / delete / archive views."""

from datetime import datetime
from urllib.parse import urlencode

from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Count, Q
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone, translation
from django.utils.http import url_has_allowed_host_and_scheme
from django.utils.translation import gettext as _
from django.utils.translation import ngettext
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView, UpdateView

from core.archive import lock_tournament
from core.backups.health import current_health
from core.calendar.public import page_context, public_data
from core.calendar.ready_displays import public_choices
from core.changelog.loader import latest_release
from core.dashboard.context import timeline_context
from core.enquiries.retention import enquiries_to_delete
from core.forms.schedule_template import ScheduleTemplateForm
from core.forms.tournament import TournamentCreateForm, TournamentUpdateForm
from core.i18n import choice
from core.mixins import (
    CapabilityRequiredMixin,
    PublicOrMemberMixin,
    RegionAdminRequiredMixin,
    TournamentLockedPostMixin,
)
from core.models import (
    League,
    NotificationSettings,
    SiteSettings,
    Team,
    Tournament,
    TournamentMembership,
    tournament_tz,
)
from core.people import todo as volunteer_todo
from core.people.applications import (
    UNDECIDED,
    WAITING,
    decidable_count,
    decidable_requests,
    liftable_vetoes,
    listed_requests,
)
from core.people.join_links import shown_join_links
from core.people.models import Person
from core.people.peers import may_manage_peers, peer_rows, viewer_columns
from core.referees.schedule import (
    partition_assignments,
    published_assignments,
)
from core.roles import Cap
from core.scopes import (
    can_create_tournaments,
    is_below_committee,
    reviewable_requests,
    tournaments_editable_by,
)
from core.setup import setup_templates, wizard
from core.setup.apply_template import apply_template
from core.setup.copy_tournament import copy_setup
from core.setup.todo import (
    State,
    TodoContext,
    build_panel,
    split_by_state,
    tournament_todo,
    visible_items,
)
from core.sports import SPORTS_BY_KEY
from core.teams.contact_retention import (
    NOTHING_DELETED,
    archive_tournament,
    kept_data,
    purge_kept_data,
)
from core.teams.contacts import linked_teams
from core.views.application_panels import mark_rows
from core.views.join import join_link_context
from core.views.venue_screen import share_links
from core.views.volunteer_form import volunteer_link
from core.web.crud import (
    ConfirmDeleteView,
    FailedSaveStatusMixin,
    FormPageMixin,
    UniqueRaceMixin,
)
from core.web.current_things import application_state, volunteer_page_url
from core.web.landing import (
    interview_todo_lines,
    is_over,
    landing_url,
    review_todo_lines,
    team_cards,
    tournament_cards,
    tournament_status,
)
from core.web.nav import NextUrlMixin
from core.web.picklists import league_filter_groups
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    multi_cleaner,
    resolve_filters,
)
from core.web.widgets import league_label
from soccer.services import live_dropouts

#: The League filter's row for the to-dos of the whole tournament.
NO_LEAGUE = "none"


def todo_filter_spec(leagues) -> FilterSpec:
    """The dashboard's to-do filter, saved per user: ``?todo=`` (one of
    ``core.people.todo.CATEGORIES``), ``?league=`` (ids of ``leagues``, or :data:`NO_LEAGUE`)
    and ``?wide=off`` (the tournament-wide to-dos hidden)."""
    return FilterSpec(
        key="dashboard_todo",
        fields={
            "todo": lambda raw: raw if raw in dict(volunteer_todo.CATEGORIES) else None,
            "league": multi_cleaner({NO_LEAGUE, *(str(league.pk) for league in leagues)}),
            "wide": lambda raw: raw if raw == "off" else None,
        },
        multi=frozenset({"league"}),
        # The schedule's day tab stays through a change of the filter.
        carry=("day",),
    )


class HomeView(TemplateView):
    """``/``: the caller's tasks, then the visible tournaments as cards in two groups.

    When the caller has a landing page (``landing_url``: their volunteer page, their one own
    tournament, else the active one), a ``/`` that does not come from a page of this site goes
    there instead, every time. The logo and the Home link send a referer from this site, so
    they still reach Home."""

    template_name = "home.html"

    def get(self, request, *args, **kwargs):
        from_inside = url_has_allowed_host_and_scheme(
            request.headers.get("referer"), allowed_hosts={request.get_host()}
        )
        if not from_inside and (url := landing_url(request.user)):
            return redirect(url)
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        ctx["cards"] = tournament_cards(user)
        ctx["can_create_tournament"] = can_create_tournaments(user)
        if not user.is_authenticated:
            return ctx
        ctx["changelog_latest"] = latest_release()
        if ctx["can_create_tournament"]:
            ctx["requests_to_review"] = reviewable_requests(user).count()
        else:
            ctx["has_organizer_requests"] = user.organizer_requests.exists()
        if user.is_superuser:
            health = current_health(timezone.now())
            ctx["backup_problems"] = health.problems if health.level == "danger" else ()
        ctx["team_cards"] = team_cards(user)
        ctx["review_todo"] = review_todo_lines(user)
        ctx["interview_todo"] = interview_todo_lines(user)
        # A request someone has not decided yet stays visible here (W-24).
        ctx["pending_requests"] = list(
            user.person_records.filter(status__in=UNDECIDED)
            .select_related("tournament")
            .order_by("-applied_at")
        )
        referee_ids = list(
            user.person_records.filter(referee__isnull=False).values_list("referee", flat=True)
        )
        if referee_ids:
            upcoming, _unscheduled, _past = partition_assignments(
                published_assignments(referee_ids)
            )
            ctx["next_match"] = upcoming[0] if upcoming else None
            ctx["upcoming_count"] = len(upcoming)
        return ctx


class PublicCalendarDataView(PublicOrMemberMixin, View):
    """GET JSON: the read-only tournament calendar as the public sees it (``core.calendar.public``),
    the same for every caller; ``?league=<abbrev>`` cuts it to that league's items and
    ``?view=list`` adds the list view as HTML."""

    def get(self, request, *args, **kwargs):
        if request.GET.get("english"):
            choice.keep_english(request)  # like the page that shows it
        league = None
        if abbrev := request.GET.get("league"):
            league = get_object_or_404(self.tournament.leagues, abbrev=abbrev.upper())
        with_list = request.GET.get("view") == "list"
        return JsonResponse(public_data(self.tournament, league=league, with_list=with_list))


class TournamentDashboardView(PublicOrMemberMixin, TemplateView):
    template_name = "tournament/dashboard.html"

    def get(self, request, *args, **kwargs):
        if request.GET.get("team"):
            try:
                team_pk = int(request.GET["team"])
            except ValueError:
                raise Http404 from None
            team = get_object_or_404(Team, pk=team_pk, league__tournament=self.tournament)
            return redirect(
                "tournament:team_schedule",
                slug=self.tournament.slug,
                abbrev=team.league.abbrev,
                team_pk=team.pk,
            )
        return super().get(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        user = self.request.user
        # Visitors and people below the committee get the public page (hero, team finder,
        # league cards); committee and above keep the workspace.
        public_view = not user.is_authenticated or is_below_committee(self.staff)
        ctx["public_view"] = public_view
        if (
            not public_view
            and not self.tournament.is_archived
            and Cap.RESULTS_CORRECT in self.staff.caps(sport="soccer")
        ):
            # Before the to-dos are read: what drops out in between then counts as not shown yet.
            ctx["known_dropouts"] = live_dropouts.shown(self.tournament)
        with translation.override("en"):  # as the page will be, if there is any of it to show
            ctx["todo_panel"], ctx["todo_filter"] = (
                self._todo_panel() if self.has_staff_role or not public_view else (None, None)
            )
            if user.is_authenticated and Cap.TOURNAMENT_SETTINGS not in self.staff.caps():
                ctx.update(self._to_decide())
        if not public_view or ctx["todo_panel"] or ctx.get("decides"):
            # The workspace, the to-dos and the applications to decide are not translated yet.
            choice.keep_english(self.request)
        # Committee and hosts reach a team's schedule from the Teams lists and the team page
        # (#384). ``?team=`` still redirects for everyone.
        ctx["schedule_teams"] = (
            Team.objects.filter(league__tournament=self.tournament)
            .select_related("league")
            .order_by("name", "league__order")
            if public_view
            else Team.objects.none()
        )
        ctx["team_finder_choices"] = [
            ("", _("Choose a team")),
            *((t.pk, f"{t.name} · {t.league.name}") for t in ctx["schedule_teams"]),
        ]
        if public_view:
            ctx.update(self._public_context())
            # The tournament calendar card replaces the "Other calendar items" list (#178).
            query = urlencode(choice.same_language(self.request))
            url = self.url("tournament:public_calendar")
            ctx["public_calendar"] = page_context(self.tournament, f"{url}?{query}".rstrip("?"))
            if user.is_authenticated:
                ctx["my_tasks"] = self._my_tasks()
                ctx["my_application"] = self._my_application()
        # A past event (a rerun, or a copy with last year's dates): every dated task is overdue.
        ctx["dates_in_past"] = (
            self.tournament.end_date < datetime.now(tournament_tz(self.tournament)).date()
        )
        catigoal_slug = (self.tournament.external_ref or {}).get("catigoal", {}).get("slug")
        ctx["is_catigoal_import"] = bool(catigoal_slug)
        if catigoal_slug and Cap.TOURNAMENT_CATIGOAL_REFRESH in self.staff.caps():
            ctx["catigoal_refresh_note"] = catigoal_refresh_note_for(self.tournament, catigoal_slug)
        if Cap.TOURNAMENT_SETTINGS in self.staff.caps():
            if self.tournament.is_public:
                ctx["share_links"] = share_links(self.request, self.tournament)
            # The wizard's banner; its open steps are also items of the to-do list, the one
            # list of what is left (SETUP-6: the old getting-started checklist is gone).
            ctx["wizard_enabled"] = wizard.enabled(self.tournament)
            ctx["wizard_open"] = wizard.open_count(self.tournament)
            # Hosts decide on the Volunteer applications page (with the roles to give); the
            # dashboard only says how many wait.
            # Changed applications are to-dos of their own.
            ctx["applications_waiting"] = decidable_count(
                self.request.user, self.tournament.slug, self.staff, where=Q(status__in=WAITING)
            )
        ctx["join_links"] = [
            join_link_context(self.request, link)
            for link in shown_join_links(self.request.user, self.tournament, self.staff)
        ]
        ctx["volunteer_link"] = volunteer_link(self.request, self.tournament)
        # VA-03: someone who already holds a role has no use for "Request to volunteer".
        ctx["can_request_to_volunteer"] = not self.staff.has_role
        ctx["notify"] = self.staff_notify_toggle()
        if not public_view:
            todo_ctx, todos = self._todos
            ctx["league_total"] = len(todo_ctx.leagues)
            ctx["team_total"] = sum(todo_ctx.team_counts.values())
            # The volunteer to-dos the box's applications line already counts.
            said_above = ()
            if ctx.get("applications_waiting") or ctx.get("decidable_requests"):
                said_above = ("applications", "held")
            ctx.update(
                timeline_context(
                    self.tournament,
                    request=self.request,
                    staff=self.staff,
                    todo_ctx=todo_ctx,
                    todos=todos,
                    said_above=said_above,
                    wizard_line=bool(ctx.get("wizard_open")),
                )
            )
        return ctx

    def _to_decide(self) -> dict:
        """Committees and other volunteers who may decide requests see them here, with the steps
        open to them and the comments: an approval group member has no other page. ``decides``:
        there is anything of it to show."""
        user, tournament = self.request.user, self.tournament
        requests = decidable_requests(user, tournament, self.staff)
        listed = listed_requests(user, tournament, self.staff)
        mark_rows(self, requests + listed, "waiting")
        found = {
            "decidable_requests": requests,
            "listed_requests": listed,
            "liftable_vetoes": liftable_vetoes(user, tournament, self.staff),
        }
        if may_manage_peers(user, tournament, self.staff):
            found["peer_rows"] = peer_rows(user, tournament)
            found["peer_columns"] = viewer_columns(user, tournament)
        return {**found, "decides": any(found.values())}

    def _public_context(self):
        """The hero's status and sport chips, and the league cards with their public page."""
        tournament = self.tournament
        today = datetime.now(tournament_tz(tournament)).date()
        status, days = tournament_status(tournament, today)
        if status == "live":
            hero_status = ("ok", _("Live now"))
        elif status == "upcoming":
            hero_status = (
                "accent",
                _("Upcoming · tomorrow")
                if days == 1
                else ngettext("Upcoming · in %(days)s day", "Upcoming · in %(days)s days", days)
                % {"days": days},
            )
        else:
            hero_status = ("mute", _("Finished"))
        leagues = list(
            tournament.leagues.annotate(team_count=Count("teams")).order_by("order", "name")
        )
        chips: dict[str, int] = {}
        for league in leagues:
            league.sport = SPORTS_BY_KEY.get(league.league_type)
            league.public_url = _league_public_url(tournament.slug, league)
            chips[league.league_type] = chips.get(league.league_type, 0) + 1
        return {
            "hero_status": hero_status,
            "sport_chips": [
                (SPORTS_BY_KEY[key], count) for key, count in chips.items() if key in SPORTS_BY_KEY
            ],
            "league_cards": leagues,
            "league_names": ", ".join(league.name for league in leagues),
            # The Displays card's pick list: the public displays by group; none: no card.
            "public_displays": public_choices(tournament) if tournament.is_public else [],
            "team_total": sum(league.team_count for league in leagues),
            # "Help at this tournament" is for people who hold no role or link here yet.
            "show_help": self.public_caller,
        }

    def _my_tasks(self):
        """The "Your tasks here" lines of a signed-in person below the committee."""
        from documents.review_todo import todo_count

        user, tournament = self.request.user, self.tournament
        tasks = {}
        referee_ids = list(
            tournament.referees.filter(person__user=user).values_list("pk", flat=True)
        )
        if referee_ids:
            upcoming, _unscheduled, _past = partition_assignments(
                published_assignments(referee_ids)
            )
            tasks["next_match"] = upcoming[0] if upcoming else None
            tasks["upcoming_count"] = len(upcoming)
        if self.staff.reviewed:
            tasks["review_count"], _changed = todo_count(user, tournament)
        tasks["teams"] = list(
            linked_teams(user).filter(league__tournament=tournament).order_by("name")
        )
        return tasks

    def _my_application(self) -> dict | None:
        """The caller's state as a volunteer here, also when an organizer added them by hand;
        None without one, once declined, or when the tournament they were accepted for is over."""
        person = self.tournament.people.filter(user=self.request.user).first()
        if person is None or person.status == Person.Status.DECLINED:
            return None
        waiting = person.status != Person.Status.APPROVED
        if not waiting and is_over(self.tournament):
            return None
        return {
            "url": volunteer_page_url(self.tournament),
            "state": application_state(person),
            "waiting": waiting,
        }

    def _todo_panel(self):
        """Every league's to-dos in one list: what is left, what is done and what was dismissed
        (#386), each row tagged with the leagues it counts for; and its filter
        (:func:`todo_filter_spec`, saved per user).

        The League filter offers the leagues whose to-dos the viewer sees or which they hold a
        capability in (an OnStage league only while it has a to-do), and "No league" for the to-dos of the
        whole tournament; ticking none means every league. A row of the whole tournament shows
        while the "Show tournament-wide to-dos" switch is on ("No league" turns it on); a row of
        leagues while no league is ticked or one of its leagues is. "All volunteer to-dos"
        (``?todo=volunteers``) shows every volunteer to-do, whatever the League filter and the
        switch say.

        The list leaves the dashboard when every item is done and no filter is on. It is folded
        unless a filter is on: "Needs you" above it names what is urgent.
        """
        todo_ctx = TodoContext.load(self.tournament, staff=self.staff, user=self.request.user)
        started = todo_ctx.now >= todo_ctx.event_start
        grouped = tournament_todo(self.tournament, staff=self.staff, ctx=todo_ctx)
        items = [item for league_items in grouped.values() for item in league_items]
        visible = visible_items(items, self.staff)
        # The timeline reads the unfiltered list and what was loaded for it.
        self._todos = todo_ctx, visible
        tagged = {pk for item in visible for pk in item.league_ids}
        offered = [
            league
            for league in todo_ctx.leagues
            if league.pk in tagged
            or (league.league_type != League.Type.ONSTAGE and self.staff.caps(league))
        ]
        spec = todo_filter_spec(offered)
        state = resolve_filters(self.request, self.tournament, spec)
        ticked = set(state.values.get("league", []))
        if NO_LEAGUE in ticked:  # "No league" shows the tournament's to-dos: the switch is on
            state.values.pop("wide", None)
            state.raw.pop("wide", None)
        wide_on = "wide" not in state.values
        only = state.values.get("todo", "")
        if only:
            items = [item for item in items if volunteer_todo.in_category(item, only)]
        if (ticked or not wide_on) and only != volunteer_todo.ALL:
            pks = {int(pk) for pk in ticked - {NO_LEAGUE}}
            items = [
                item
                for item in items
                if (wide_on if item.tournament_wide else not ticked or item.league_ids & pks)
            ]
        panel = build_panel(
            items,
            staff=self.staff,
            now=todo_ctx.now,
            started=started,
            read_only=self.tournament.is_archived,
        )
        labels = dict(volunteer_todo.CATEGORIES)
        todo_filter = {
            "value": only,
            "label": labels.get(only, ""),
            "choices": [("", "All to-dos"), *volunteer_todo.CATEGORIES],
            # The Show control, while the viewer has a volunteer to-do or it is on.
            "categories": bool(only)
            or any(volunteer_todo.is_volunteer_item(item) for item in visible),
            "league_choices": [(NO_LEAGUE, "No league"), *league_filter_groups(offered)],
            "league_selected": state.values.get("league", []),
            "wide_on": wide_on,
            # "All volunteer to-dos" passes over the League filter and the switch: say so.
            "every_note": only == volunteer_todo.ALL and bool(ticked or not wide_on),
        }
        todo_filter |= filter_bar_context(
            spec,
            state,
            shown=panel.open_count,
            total=len(split_by_state(visible)[State.OPEN]),
            noun="open to-do",
            league_field="",
            choices=(
                (
                    "league",
                    "League",
                    {
                        NO_LEAGUE: "No league",
                        **{str(league.pk): league_label(league) for league in offered},
                    },
                ),
                ("wide", "Whole tournament", {"off": "hidden"}),
                ("todo", "Show", labels),
            ),
        )
        if (panel.empty or panel.all_done) and not state.values:
            return None, todo_filter
        todo_filter["collapsed"] = not state.values
        return panel, todo_filter

    def staff_notify_toggle(self):
        """The own schedule-email switch for a staff or volunteer account that can run team
        events (#435); ``None`` for everyone else, and where #184 is not part of the build."""
        user = self.request.user
        if not user.is_authenticated:
            return None
        try:
            from core.notifications.audience import has_extra_role
            from core.notifications.optin import own_toggle
        except ImportError:
            return None
        return own_toggle(user, self.tournament) if has_extra_role(user, self.tournament) else None


def _league_public_url(slug, league) -> str | None:
    """The league's results for visitors: its full standings page; else none."""
    if league.league_type in ("soccer", "rescue"):
        return reverse("soccer:league_standings", kwargs={"slug": slug, "abbrev": league.abbrev})
    return None


def catigoal_refresh_note_for(tournament, slug) -> str:
    """What the dashboard's "Refresh from CatiGoal" replaces, in numbers (D-V1-15): only
    matches that came from CatiGoal and are still scheduled are overwritten from the feed."""
    from soccer.models import Match

    matches = Match.objects.filter(stage__league__tournament=tournament)
    imported = matches.filter(external_ref__has_key="catigoal")
    overwritable = imported.filter(status=Match.Status.SCHEDULED).count()
    played = imported.exclude(status=Match.Status.SCHEDULED).count()
    own = matches.exclude(external_ref__has_key="catigoal").count()
    return (
        f"Refresh from CatiGoal ({slug})? Times, fields and teams of {overwritable} "
        f"imported match{'es' if overwritable != 1 else ''} that are still scheduled are replaced "
        f"with the current CatiGoal values. {played} played or closed imported "
        f"match{'es' if played != 1 else ''} and {own} match{'es' if own != 1 else ''} added here "
        "are not touched. New CatiGoal matches are added. You see the counts of what changed afterwards."
    )


class TournamentVisibilityView(CapabilityRequiredMixin, View):
    """POST ``public=1`` makes the tournament public, anything else makes it private (W-29)."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        make_public = request.POST.get("public") == "1"
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk)
            if tournament.is_public != make_public:
                tournament.is_public = make_public
                tournament.save(update_fields=["is_public", "updated_at"])
        messages.success(
            request,
            "The tournament is now public: anyone with the link can see it."
            if make_public
            else "The tournament is now private: only people with a role, team or request at it, "
            "and admins, can see it.",
        )
        return redirect("tournament:dashboard", slug=self.tournament.slug)


SLUG_RACE_MESSAGE = "A tournament with this slug was just created. Try a different slug."


def create_tournament(form: TournamentCreateForm, host) -> Tournament:
    """Save ``form`` and make ``host`` (unless None) its Host, atomically.

    Raises ``IntegrityError`` when a concurrent create took the slug:
    validate_unique catches the usual duplicate, but two creates can both pass
    it and race at the UNIQUE constraint.
    """
    with transaction.atomic():
        # Its built-in roles come with the row (``core.models``); the form stores its ticks.
        tournament = form.save()
        if host is not None:
            TournamentMembership.objects.create(
                user=host, tournament=tournament, role=TournamentMembership.Role.HOST
            )
        # Notifications and public follow are ON for a new tournament (Q6, 2026-11-03). They only
        # ever concern published items, and the welcome mail waits for the first publish.
        NotificationSettings.objects.get_or_create(
            tournament=tournament,
            defaults={
                "enabled": True,
                "public_follow_enabled": True,
                "enabled_at": timezone.now(),
                "enabled_by": host,
            },
        )
        # The "Start from" template (#310): its tournament-level defaults, then the wizard.
        source_slug = form.cleaned_data.get("copy_from", "")
        template = setup_templates.load(form.cleaned_data.get("start_from", ""))
        if source_slug:
            # Copy the setup of an earlier tournament instead (#310 W7): never the people.
            source = tournaments_editable_by(form._user).get(slug=source_slug)
            form.copy_report = copy_setup(source, tournament)
        elif template is not None:
            apply_template(
                tournament, template, keep_hours=bool(form.cleaned_data.get("day_starts_at"))
            )
        wizard.enable(tournament, steps={"basics": wizard.DONE})
        wizard.go(tournament, wizard.Position("leagues"))
    return tournament


class TournamentCreateView(RegionAdminRequiredMixin, FailedSaveStatusMixin, FormView):
    """The creating region admin becomes host; site admins get no redundant membership.

    Signed-in users who administer no region are sent to the organizer request form.
    """

    template_name = "tournament/create.html"
    form_class = TournamentCreateForm

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated and not can_create_tournaments(request.user):
            return redirect("core:organizer_request_create")
        return super().dispatch(request, *args, **kwargs)

    def get_form_kwargs(self):
        return {**super().get_form_kwargs(), "user": self.request.user}

    def form_valid(self, form):
        user = self.request.user
        try:
            tournament = create_tournament(form, None if user.is_superuser else user)
        except IntegrityError:
            form.add_error("slug", SLUG_RACE_MESSAGE)
            return self.form_invalid(form)
        report = getattr(form, "copy_report", None)
        if report is not None:
            messages.info(self.request, report.summary())
        # On to the setup wizard (#310): the create form was its Basics step, so it opens on
        # the Leagues step.
        return redirect(wizard.page_url(tournament, wizard.position(tournament)))


# The form saves the tournament loaded at dispatch, is_archived included: under the
# lock, an archive that committed since refuses instead of being written back (#213).
class TournamentUpdateView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, FormPageMixin, UniqueRaceMixin, UpdateView
):
    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = TournamentUpdateForm
    template_name = "tournament/edit.html"
    submit_label = "Save"
    integrity_error_field = "slug"
    integrity_error_message = "A tournament with this slug already exists. Try a different slug."

    def get_object(self, queryset=None):
        return self.tournament

    def get_form_title(self):
        return "Settings"

    def get_success_url(self):
        if wizard.on_step(self.request, self.tournament, "basics"):
            # In the wizard the host stays on the step; Continue in the bar goes on.
            return self.url("tournament:edit", slug=self.object.slug)
        return self.url("tournament:dashboard", slug=self.object.slug)

    def get_cancel_url(self):
        return self.url("tournament:dashboard")


class ScheduleSettingsView(
    TournamentLockedPostMixin, CapabilityRequiredMixin, NextUrlMixin, FormPageMixin, UpdateView
):
    """Honours ``next`` so auto-place's "Auto-placement enabled" fix link returns there."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    form_class = ScheduleTemplateForm
    template_name = "tournament/schedule_settings.html"
    submit_label = "Save"

    def get_object(self, queryset=None):
        return self.tournament.schedule_template

    def form_valid(self, form):
        response = super().form_valid(form)
        if any(name in form.changed_data for name in form.CONFLICT_RULE_FIELDS):
            # Switching a conflict rule on can put assigned referees in conflict (D-V1-14).
            from soccer.referees.conflict_alerts import notify_new_conflicts

            notify_new_conflicts(self.tournament)
        return response

    def get_form_title(self):
        return "Schedule settings"

    def get_success_url(self):
        return self.get_next_url() or self.url("tournament:dashboard")


# The delete re-checks the archive on the locked tournament row (#213).
class TournamentDeleteView(TournamentLockedPostMixin, CapabilityRequiredMixin, ConfirmDeleteView):
    required_caps = Cap.TOURNAMENT_SETTINGS
    confirm_field = "confirm_slug"
    submit_label = "Confirm delete"
    success_url = "/"
    protected_message = (
        "This tournament cannot be deleted because it contains teams in stages that "
        "reference teams with protected relationships. Withdraw or remove stage "
        "entries first, or archive the tournament instead."
    )

    def get_object(self, queryset=None):
        return self.tournament

    def get_confirm_value(self):
        return self.object.slug

    def get_confirm_heading(self):
        return f"Delete {self.object.name}?"

    def get_confirm_warning(self):
        return (
            "Deleting this tournament will also delete all attached leagues, stages, teams, "
            "matches, and memberships. Make sure you have any needed backup before proceeding."
        )

    def get_cancel_url(self):
        # Delete is started from Settings.
        return self.url("tournament:edit")

    def on_protected(self):
        messages.error(self.request, self.protected_message)
        return redirect(self.get_cancel_url())


class TournamentArchiveView(CapabilityRequiredMixin, TemplateView):
    """GET confirms, POST sets the posted direction; auditlog records the toggle.

    The form posts the target state rather than "toggle", so a stale second tab
    cannot flip an archive straight back.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    template_name = "tournament/archive_confirm.html"
    allow_when_archived = True  # the unarchive switch must stay reachable

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["deletes_data"] = SiteSettings.deletes_data()
        ctx["kept"] = kept = kept_data(self.tournament)
        ctx["purge_count"] = kept.contacts
        ctx["blank_count"] = kept.people
        ctx["draft_count"] = kept.drafts
        ctx["proof_count"] = kept.proofs
        if ctx["deletes_data"] and kept.enquiries:
            ctx["archive_enquiries"] = enquiries = list(
                enquiries_to_delete(self.tournament)
                .annotate(message_count=Count("messages"))
                .order_by("-last_message_at", "-id")
            )
            ctx["waiting_count"] = sum(e.awaits_staff and not e.is_done for e in enquiries)
        return ctx

    def post(self, request, *args, **kwargs):
        target = {"1": True, "0": False}.get(request.POST.get("archive"))
        if target is None:
            return HttpResponseBadRequest("Missing archive direction.")
        with transaction.atomic():
            _tournament, purged = archive_tournament(
                self.tournament.pk, actor=request.user, archived=target
            )
        if not target:
            message = "Tournament unarchived; editing is enabled again."
        elif purged is None:
            message = f"Tournament archived; it is now read-only. {NOTHING_DELETED}"
        else:
            message = f"Tournament archived; it is now read-only. {purged.summary()}".rstrip()
        messages.success(request, message)
        return redirect(self.url("tournament:dashboard"))


class TournamentArchiveDeleteKeptView(CapabilityRequiredMixin, View):
    """POST "Delete kept data": delete what an archive kept while the site switch
    ``archive_deletes_data`` was off (#692). Writes nothing while it is off or the tournament
    is live."""

    required_caps = Cap.TOURNAMENT_SETTINGS
    allow_when_archived = True  # it exists for archived tournaments only

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            tournament = lock_tournament(self.tournament.pk, refuse_archived=False)
            if not tournament.is_archived:
                messages.error(
                    request,
                    "Only an archived tournament has kept data to delete; archiving this one "
                    "deletes it.",
                )
            elif (purged := purge_kept_data(tournament, request.user)) is None:
                messages.error(request, NOTHING_DELETED)
            else:
                messages.success(request, purged.summary() or "Nothing was left to delete.")
        return redirect(self.url("tournament:archive"))

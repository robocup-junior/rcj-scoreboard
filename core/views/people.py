"""The People area: Everyone (every person with their roles, organizers on top), adding and
deleting a person. The CSV import is ``people_import``, the Roles page ``role_setup``.

Organizers (hosts, region admins, site admins) see everyone; a sport's committee
(``volunteers.manage`` there) sees, adds and gives roles to the people of its sport. Editing a
person, deleting, importing and the Roles page are organizers' only: these rows hold personal
data. Roles are given through ``core.people.role_tokens`` (``assign_roles``, gated by
``assignable_roles``); every save that gives roles mails them once (``_notify``).
"""

import logging
from functools import cached_property

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import PermissionDenied, ValidationError
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Q, Value, When
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.template.loader import render_to_string
from django.views import View
from django.views.generic import ListView
from django.views.generic.edit import CreateView

from core.archive_views import TournamentLockedPostMixin
from core.forms.volunteer import PersonForm
from core.ids import parse_pks
from core.mail.volunteer_texts import address, notify_grant
from core.mixins import CapabilityRequiredMixin
from core.models import (
    League,
    Person,
    RegionAdmin,
    TournamentMembership,
)
from core.people.accommodation_beds import astray_pks, astray_warnings
from core.people.applications import wishes_changed
from core.people.grid import assignment_stats, attach_cells, attach_role_summaries, grid_groups
from core.people.models import in_discipline, in_leagues
from core.people.referee_loss import (
    refuse_referee_loss,
)
from core.people.role_rules import gained_warnings
from core.people.role_tokens import (
    assign_roles,
    assigned_tokens,
    editable_options,
    group_options,
    guarded_tokens,
    holding,
    role_options,
    without_roles,
)
from core.people.service import (
    permission_role,
    refused_message,
)
from core.people.updates import note_unread, referee_updated_ids
from core.roles import Cap, Sport
from core.views.badges import people_badge_context
from core.views.onsite import PeopleLayoutMixin, onsite_context
from core.web.crud import FormPageMixin
from core.web.nav import NextUrlMixin, append_next, safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    clean_text,
    filter_bar_context,
    leagues_cleaner,
    multi_cleaner,
    resolve_filters,
    sport_key,
)

logger = logging.getLogger(__name__)


class _PeopleManagerMixin(CapabilityRequiredMixin):
    """Organizers only: the pages holding everyone's personal data and the role setup."""

    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE


def _notify(granted) -> None:
    """Mail each ``(person, newly granted permission keys)`` pair once: their account, or their
    e-mail before they have one (``address``)."""
    for volunteer, keys in granted:
        if keys and address(volunteer):
            roles = [permission_role(volunteer.tournament, key) for key in keys]
            notify_grant(volunteer, volunteer.tournament, roles)


class _PersonScopedMixin(_PeopleManagerMixin):
    @cached_property
    def person(self) -> Person:
        # Scoped to the URL tournament so a foreign person pk 404s.
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

    def get_object(self, queryset=None):
        return self.person


# The sports with a People page of their own among their tools, and its URL name.
SPORT_LIST_URLS = {
    League.Type.RESCUE: "rescue:people",
    League.Type.SOCCER: "soccer:people",
    League.Type.ONSTAGE: "onstage:people",
}


class _PeopleAccessMixin(CapabilityRequiredMixin):
    """Everyone and what it posts: ``volunteers.manage`` in some sport. An organizer sees the
    whole tournament, or one sport with ``?sport=``; anyone else (a sport's committee) sees the
    people of a sport they manage: the one ``?sport=`` names, else their first. A sport's own
    tool page (``fixed_sport``) needs the capability in that sport."""

    required_caps = Cap.VOLUNTEERS_MANAGE
    fixed_sport = ""

    @cached_property
    def is_host(self) -> bool:
        # Only organizers hold the tournament-wide capabilities.
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps()

    @cached_property
    def sport(self) -> str:
        if self.fixed_sport:
            return self.fixed_sport
        asked = self.request.GET.get("sport", "")
        if self.is_host:
            return asked if asked in League.Type.values else ""
        managed = self.staff.managed_sports
        if asked in managed:
            return asked
        return next((value for value, _ in League.Type.ordered_choices() if value in managed), "")

    @cached_property
    def options(self):
        return editable_options(self.tournament, self.sport, organizer=self.is_host)

    @cached_property
    def guarded_tokens(self) -> set[str]:
        """The role tokens a save changes only against what the page showed: the permission
        roles and the referee role (:func:`core.people.role_tokens.assign_roles`)."""
        return guarded_tokens(self.options)

    @cached_property
    def list_url(self) -> str:
        """Where this page's people are listed: a sport's tool page for that page, else
        Everyone (with the page's sport)."""
        if self.fixed_sport:
            return self.url(SPORT_LIST_URLS[self.fixed_sport])
        url = self.url("tournament:people")
        return f"{url}?sport={self.sport}" if self.sport else url


NOT_SET = "none"


class PeopleListView(PeopleLayoutMixin, _PeopleAccessMixin, ListView):
    """Everyone: the organizers, then every approved person with their roles (table or grid,
    saved as they are ticked); organizers also get the On site layout, check-ins and food
    vouchers (``core.views.onsite``)."""

    template_name = "people/list.html"
    context_object_name = "people"

    @cached_property
    def filter_spec(self) -> FilterSpec:
        sport_leagues = (
            self.tournament.leagues.filter(league_type=self.sport) if self.sport else None
        )
        fields = {
            "q": clean_text,
            "league": leagues_cleaner(
                self.tournament,
                within=None if sport_leagues is None else sport_leagues.values("pk"),
            ),
            "role": multi_cleaner({option.token for option in self.options}),
            "unassigned": lambda raw: raw if raw == "1" else None,
        }
        if not self.sport:
            fields["league_type"] = multi_cleaner({*League.Type.values, NOT_SET})
        return FilterSpec(
            key=sport_key("people", self.sport),
            fields=fields,
            multi=frozenset({"league", "league_type", "role"}),
            carry=("sport",),
        )

    @cached_property
    def filter_state(self):
        return resolve_filters(self.request, self.tournament, self.filter_spec)

    @cached_property
    def filters(self) -> dict:
        values = self.filter_state.values
        types = [self.sport] if self.sport else values.get("league_type", [])
        roles = values.get("role", [])
        return {
            "q": values.get("q", ""),
            "leagues": values.get("league", []),
            # Several may be picked (pick lists); empty means all. The single-value keys are
            # for the grid: set only when exactly one is picked.
            "league_types": types,
            "league_type": types[0] if len(types) == 1 else "",
            "roles": roles,
            "role": roles[0] if len(roles) == 1 else "",
            "unassigned": "unassigned" in values,
        }

    def in_scope(self):
        """The approved people of the page's sport (every one without a sport): the total the
        filters narrow."""
        people = self.tournament.people.filter(status=Person.Status.APPROVED)
        return in_discipline(people, self.sport) if self.sport else people

    def get_queryset(self):
        if self.layout == "onsite":  # it lists its own rows
            return Person.objects.none()
        filters = self.filters
        qs = self.tournament.people.filter(status=Person.Status.APPROVED).annotate(
            experience_count=Count("experience", distinct=True)
        )
        if filters["q"]:
            query = filters["q"]
            qs = qs.filter(
                Q(first_name__icontains=query)
                | Q(last_name__icontains=query)
                | Q(email__icontains=query)
                | Q(preferences__icontains=query)
                | Q(external_id__iexact=query)
            )
        if filters["leagues"]:
            qs = in_leagues(qs, filters["leagues"])
        if filters["league_types"]:
            wanted = Q(pk__in=[])
            for kind in filters["league_types"]:
                if kind == NOT_SET:
                    wanted |= Q(league_type="")
                else:
                    wanted |= Q(
                        pk__in=in_discipline(self.tournament.people.all(), kind).values("pk")
                    )
            qs = qs.filter(wanted)
        if filters["roles"]:
            held_pks = set()
            for token in filters["roles"]:
                held_pks |= set(
                    holding(self.tournament.people.all(), token).values_list("pk", flat=True)
                )
            qs = qs.filter(pk__in=held_pks)
        if filters["unassigned"]:
            qs = without_roles(qs)
        # Pre-sorted by league type so a host works through one family at a time; those
        # with none set come last.
        not_set = Case(
            When(league_type="", then=Value(1)), default=Value(0), output_field=IntegerField()
        )
        by_type = Case(
            *(
                When(league_type=key, then=Value(position))
                for position, (key, _label) in enumerate(League.Type.ordered_choices())
            ),
            default=Value(99),
            output_field=IntegerField(),
        )
        return qs.distinct().order_by(not_set, by_type, "last_name", "first_name", "id")

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        people = ctx["people"]
        attach_role_summaries(people, self.options)
        if self.request.GET.get("badges") == "1":
            self.template_name = "badges/preview.html"
            return {**ctx, **people_badge_context(self, people)}
        ctx["is_host"] = self.is_host
        ctx["may_manage_organizers"] = Cap.TOURNAMENT_HOSTS_MANAGE in self.staff.caps()
        if ctx["may_manage_organizers"]:
            ctx["known_accounts"] = known_accounts(self.tournament)
        ctx["sport"] = self.sport
        ctx["sport_label"] = League.Type(self.sport).label if self.sport else ""
        ctx["list_url"] = self.list_url
        ctx["on_tool_page"] = bool(self.fixed_sport)
        # The sport rides along: a member of two sports' committees adds to the one shown; from
        # a sport's tool page, Add person returns to that page.
        ctx["create_url"] = append_next(
            self.url("tournament:person_create") + (f"?sport={self.sport}" if self.sport else ""),
            self.list_url if self.fixed_sport else None,
        )
        ctx["assign_url"] = self.url("tournament:people_inline_assign") + (
            f"?sport={self.sport}" if self.sport else ""
        )
        ctx["memberships"] = (
            TournamentMembership.objects.filter(tournament=self.tournament)
            .select_related("user")
            .order_by("user__email")
        )
        ctx["inherited_admins"] = (
            RegionAdmin.objects.filter(region=self.tournament.region)
            .select_related("user")
            .order_by("user__email")
        )
        ctx["layout"], ctx["layout_queries"] = self.layout, self.layout_queries()
        ctx["onsite_offered"] = self.onsite_offered
        ctx.update(assignment_stats(self.tournament, sport=self.sport))
        if self.layout == "onsite":
            return ctx | onsite_context(self)
        ctx["filters"] = self.filters
        ctx["filter_league_types"] = League.Type.ordered_choices()
        discipline_pick = [*League.Type.ordered_choices(), (NOT_SET, "Not set")]
        role_flat = {o.token: o.label for o in self.options}
        leagues = self.tournament.leagues.order_by("order", "abbrev")
        # Grouped like the grid and the pickers: general roles, each sport's (Referee with
        # Soccer's), then each league's.
        role_pick = [
            (group.label, [(o.token, o.label) for o in group.options])
            for group in group_options(self.options, leagues)
        ]
        ctx["leagues"] = leagues.filter(league_type=self.sport) if self.sport else leagues
        ctx["discipline_pick"] = discipline_pick
        ctx["role_pick"] = role_pick
        ctx.update(
            filter_bar_context(
                self.filter_spec,
                self.filter_state,
                shown=len(people),
                total=self.in_scope().count(),
                noun="person",
                plural="people",
                q_label="Name or e-mail",
                choices=(
                    ("league_type", "Sport", dict(discipline_pick)),
                    ("role", "Role", role_flat),
                    ("unassigned", "Without roles", {"1": "yes"}),
                ),
            )
        )
        ctx["other_raw"] = {"view": "grid"} if self.layout == "grid" else {}
        # The "Updated" mark: an application changed since the last decision, or (for those who
        # read the referee answers) answers with an open row.
        referee_updated = referee_updated_ids(self.staff, people)
        for person in people:
            person.updated = (
                wishes_changed(person) or note_unread(person) or person.pk in referee_updated
            )
            # The permission roles this row is rendered with: posted back so a save only
            # changes what the page showed (see PeopleInlineAssignView).
            person.shown_staff = sorted(person.assigned_tokens & self.guarded_tokens)
        if self.layout == "grid":
            ctx["grid_groups"] = grid_groups(
                self.tournament.leagues.all(),
                self.options,
                league_type=self.filters["league_type"],
                people=people,
            )
        attach_cells(self.tournament, people, self.options, ctx.get("grid_groups", ()))
        return ctx


class RescuePeopleListView(PeopleListView):
    """A sport's People tool: ``volunteers.manage`` in that sport, declared on the class so the
    route's gate is visible without a request."""

    fixed_sport = capability_sport = League.Type.RESCUE


class SoccerPeopleListView(PeopleListView):
    fixed_sport = capability_sport = League.Type.SOCCER


class OnStagePeopleListView(PeopleListView):
    fixed_sport = capability_sport = League.Type.ONSTAGE


class PeopleInlineAssignView(TournamentLockedPostMixin, _PeopleAccessMixin, View):
    """Save the per-row league type and roles from the table or the grid.

    The browser autosaves one row at a time and wants JSON (``X-Requested-With: fetch``);
    a plain form POST redirects back to the list as it was left, with a flash.

    Posted for one sport (``?sport=`` on the action URL; a committee always is), it only
    touches the roles that page shows: the person keeps any other sport's roles. A committee
    only reaches people of its sport, and a role the page does not offer is refused, not
    ignored (a forged POST).
    """

    http_method_names = ["post", "options"]

    @cached_property
    def editable(self) -> set[str]:
        return {option.token for option in self.options}

    def locked_post(self, request, *args, **kwargs):
        row_pks = parse_pks(request.POST.getlist("row"))
        rows = self.tournament.people.filter(pk__in=row_pks, status=Person.Status.APPROVED)
        if not self.is_host:
            rows = in_discipline(rows, self.sport)
        people = list(rows)
        if not people:
            return self.respond(request, "Nothing to save.", ok=False)

        types = {p.pk: request.POST.get(f"row_type_{p.pk}", "") for p in people}
        valid_types = {"", *League.Type.values}
        for person in people:
            if types[person.pk] not in valid_types:
                return self.respond(
                    request,
                    f"Unknown choice of Soccer, Rescue or OnStage for {person.full_name}.",
                    ok=False,
                )
            if not self.is_host and types[person.pk] != person.league_type:
                # A committee changes roles, preserving even a secondary helper's primary type.
                return self.respond(
                    request,
                    f"Only organizers can move {person.full_name} out of {self.sport}.",
                    ok=False,
                )

        held = assigned_tokens(people)
        if refused := self.refused(people, held):
            return self.respond(request, refused_message(refused), ok=False, status=403)
        astray = astray_pks(self.tournament, people)
        granted = []
        try:
            with transaction.atomic():
                granted = [self.save_row(p, types[p.pk], held[p.pk]) for p in people]
        except ValidationError as exc:
            return self.respond(request, " ".join(exc.messages), ok=False, revert=True)
        except IntegrityError:
            return self.respond(
                request,
                "Could not save: a role or person changed in the meantime. Reload the page.",
                ok=False,
            )
        _notify(granted)
        logger.info(
            "people_inline_assign",
            extra={
                "tournament_id": self.tournament.pk,
                "actor_email": request.user.email,
                "row_count": len(people),
            },
        )
        message = (
            f"Saved {people[0].full_name}." if len(people) == 1 else f"Saved {len(people)} row(s)."
        )
        notes = gained_warnings(self.tournament, people, held)
        notes += astray_warnings(self.tournament, people, astray)
        return self.respond(request, " ".join([message, *notes]), ok=True)

    def refused(self, people, held) -> set[str]:
        """Labels of the roles posted for a row that this page does not offer and the person
        does not hold: a committee role, another sport's role (unknown tokens are ignored)."""
        labels = {option.token: option.label for option in role_options(self.tournament)}
        posted = {
            token
            for person in people
            for token in self.request.POST.getlist(f"row_roles_{person.pk}")
            if token in labels and token not in self.editable and token not in held[person.pk]
        }
        return {labels[token] for token in posted}

    def save_row(self, person, league_type: str, held: set[str]) -> tuple:
        """Write one row's league type and roles; returns ``(person, newly granted keys)``.
        ``held`` is what the person holds now: roles this page doesn't show carry over."""
        posted = self.request.POST
        if person.league_type != league_type:
            person.set_disciplines([league_type])
            person.save(update_fields=["league_type", "disciplines"])
        # Absent means "no roles": clearing the last one must actually clear it.
        wanted = (held - self.editable) | (
            set(posted.getlist(f"row_roles_{person.pk}")) & self.editable
        )
        # The permission roles this row displayed: only a change against those is meant, so a
        # stale page never takes what another tab gave since.
        shown = {t for t in posted.getlist(f"shown_{person.pk}") if t in self.guarded_tokens}
        refuse_referee_loss(person, wanted, shown=shown)  # the person's page asks first
        return person, assign_roles(person, wanted, by=self.request.user, shown=shown)

    def respond(self, request, message: str, *, ok: bool, status=None, revert=False):
        """``revert``: a refusal that saved nothing, so the row goes back as it was saved."""
        if request.headers.get("X-Requested-With") == "fetch":
            # The counts move with every save, so hand back fresh markup for them.
            stats = render_to_string(
                "people/_stats.html",
                assignment_stats(self.tournament, sport=self.sport),
                request=request,
            )
            return JsonResponse(
                {"ok": ok, "message": message, "stats": stats, "revert": revert},
                status=status or (200 if ok else 400),
            )
        if status == 403:
            raise PermissionDenied(message)
        (messages.success if ok else messages.error)(request, message)
        # Back to the page that posted: a sport's tool page, or Everyone with its sport.
        if request.POST.get("page") == "tool" and self.sport in SPORT_LIST_URLS:
            back = self.url(SPORT_LIST_URLS[self.sport])
        else:
            back = self.list_url
        query = request.POST.get("query", "")
        if query:
            back += f"{'&' if '?' in back else '?'}{query}"
        return redirect(back)


class _PersonFormMixin(FormPageMixin, NextUrlMixin):
    form_class = PersonForm
    template_name = "people/form.html"
    #: The discipline a committee's new person gets ("" for organizers: they pick it).
    form_sport = ""

    def get_form_kwargs(self):
        return {
            **super().get_form_kwargs(),
            "tournament": self.tournament,
            "actor": self.request.user,
            "sport": self.form_sport,
            "referee_hours": Cap.REFEREES_MANAGE in self.staff.caps(None, Sport.SOCCER),
            "dietary": Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps(),
        }

    def form_valid(self, form):
        try:
            with transaction.atomic():
                self.object = form.save()
                granted = form.sync_related(self.object, granted_by=self.request.user)
        except ValidationError as exc:
            form.add_error("assigned_roles", exc)
            return self.form_invalid(form)
        _notify([(self.object, granted)])
        self.show_warnings(form)
        return redirect(self.get_success_url())

    def show_warnings(self, form) -> None:
        for warning in (form.discipline_warning(), *form.role_notes):
            if warning:
                messages.warning(self.request, warning)

    def back_url(self) -> str:
        return self.url("tournament:people")

    def get_success_url(self):
        # Saving returns to whatever page sent the host here (the filtered list); there is no
        # separate detail page: the edit page is the one page of a person.
        return safe_next_url(self.request) or self.back_url()

    def get_cancel_url(self):
        return safe_next_url(self.request) or self.back_url()


class PersonCreateView(_PersonFormMixin, _PeopleAccessMixin, CreateView):
    """Add a person, by e-mail with roles: organizers with any role; a sport's committee adds
    them to its sport with the roles it may give (``core.people.role_tokens.editable_options``)."""

    submit_label = "Add person"

    @property
    def form_sport(self) -> str:
        return "" if self.is_host else self.sport

    def back_url(self) -> str:
        return self.list_url

    def get_form_title(self):
        return "Add person"

    def get_form(self, form_class=None):
        form = super().get_form(form_class)
        if self.is_host:
            form.fields["email"].widget.attrs["list"] = "known-accounts"
        return form

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx["known_accounts"] = known_accounts(self.tournament) if self.is_host else []
        return ctx


def known_accounts(tournament) -> list:
    """Accounts that already work in this tournament or another of its region: what the
    organizers' e-mail fields suggest. Not every user on the site, and organizers only, so no
    one gets a directory of everyone's email."""
    from core.people.service import held_permissions
    from documents.models import Reviewer
    from soccer.models import Referee

    in_scope = Q(tournament=tournament)
    person_scope = Q(person__tournament=tournament)
    reviewer_scope = Q(league__tournament=tournament)
    if tournament.region:
        in_scope |= Q(tournament__region=tournament.region)
        person_scope |= Q(person__tournament__region=tournament.region)
        reviewer_scope |= Q(league__tournament__region=tournament.region)
    ids = (
        set(TournamentMembership.objects.filter(in_scope).values_list("user", flat=True))
        | set(
            held_permissions(person_scope, person__user__isnull=False).values_list(
                "person__user", flat=True
            )
        )
        | set(Reviewer.objects.filter(reviewer_scope).values_list("user", flat=True))
        | set(
            Referee.objects.filter(in_scope, person__user__isnull=False).values_list(
                "person__user", flat=True
            )
        )
        | set(RegionAdmin.objects.filter(region=tournament.region).values_list("user", flat=True))
    )
    return list(
        get_user_model()
        .objects.filter(pk__in=ids, is_active=True)
        .order_by("email")
        .only("email", "first_name", "last_name")
    )

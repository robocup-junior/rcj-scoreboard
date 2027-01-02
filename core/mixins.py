"""Tournament / league / stage scoping and access gates for views.

Checks run visibility -> login -> role. A tournament the caller can't see 404s exactly like a
missing one; a signed-out caller gets the sign-in page for both (``core.sign_in``), so neither
answer tells whether a private tournament exists.
"""

from functools import cached_property, wraps

from django.contrib.auth.mixins import LoginRequiredMixin, UserPassesTestMixin
from django.core.exceptions import ImproperlyConfigured, PermissionDenied
from django.db import transaction
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.functional import SimpleLazyObject
from django.utils.translation import gettext, gettext_lazy

from core.archive import TournamentArchived, lock_tournament
from core.models import League, RegionAdmin, Stage, Tournament
from core.people.models import Person
from core.people.names import shown_role_name
from core.roles import ROLES, Cap
from core.scopes import (
    StaffSnapshot,
    has_link_beyond_roles,
    is_linked_referee,
    is_linked_to,
    staff_snapshot,
    tournaments_visible_to,
)
from core.sign_in import SignInRequired, wants_json


def not_shown(request) -> Http404:
    """For a page the caller may not know of: a 404, or for a signed-out caller the sign-in page."""
    return Http404() if request.user.is_authenticated else SignInRequired()


#: The 403 page's sentence for each role a view asks for: ``RoleRequiredMixin.required_role``, or
#: what a view gives ``role_denied_message``.
_DENIED = {
    "the organizers": gettext_lazy(
        "This page is only for the organizers of %(tournament)s, its region admins and site admins."
    ),
    "organizers": gettext_lazy(
        "This page is only for organizers of %(tournament)s, its region admins and site admins."
    ),
    "organizers, a sport's committee and the junior execs": gettext_lazy(
        "This page is only for organizers, a sport's committee and the junior execs of "
        "%(tournament)s, its region admins and site admins."
    ),
    "organizers, the role's sport committee and the junior execs": gettext_lazy(
        "This page is only for organizers, the role's sport committee and the junior execs of "
        "%(tournament)s, its region admins and site admins."
    ),
    "the junior execs and the international approvers": (  # not translated: a key
        gettext_lazy(
            "This page is only for the junior execs and the international approvers of "
            "%(tournament)s, its region admins and site admins."
        )
    ),
    "the bed confirmers": (  # not translated: a key
        gettext_lazy(
            "This page is only for the bed confirmers of %(tournament)s, its region admins and "
            "site admins."
        )
    ),
    "document reviewers": gettext_lazy(
        "This page is only for document reviewers of %(tournament)s, its region admins and site "
        "admins."
    ),
    "hosts and document reviewers": (  # not translated: a key
        gettext_lazy(
            "This page is only for hosts and document reviewers of %(tournament)s, its region "
            "admins and site admins."
        )
    ),
    "interviewers": gettext_lazy(
        "This page is only for interviewers of %(tournament)s, its region admins and site admins."
    ),
    "result staff and this match's referees": (  # not translated: a key
        gettext_lazy(
            "This page is only for result staff and this match's referees of %(tournament)s, its "
            "region admins and site admins."
        )
    ),
    "soccer committee and organizers": (  # not translated: a key
        gettext_lazy(
            "This page is only for soccer committee and organizers of %(tournament)s, its region "
            "admins and site admins."
        )
    ),
    "a team contact, referee or staff member of this tournament": (  # not translated: a key
        gettext_lazy(
            "This page is only for a team contact, referee or staff member of this tournament of "
            "%(tournament)s, its region admins and site admins."
        )
    ),
}


def role_denied_message(role: str, tournament: Tournament) -> str:
    """The 403 page's reason for a missing tournament role: ``role`` is a key of ``_DENIED``.

    Every tournament role check also lets in the region's admins and site admins.
    """
    return _DENIED[role] % {"tournament": tournament.name}


class NotGrantableDenied(PermissionDenied):
    """A 403 no role grant can lift (e.g. read-only system rows); the page skips that advice."""


class RegionAdminDenied(PermissionDenied):
    """A 403 only region admin rights lift; the page says a site admin grants them."""


class SiteAdminDenied(PermissionDenied):
    """A 403 on a site-admin-only page; the page says only a site admin can help."""


class TournamentScopedMixin:
    """Resolve ``self.tournament`` from the ``slug`` URL kwarg."""

    capability_sport: str | None = None  # sport whose caps the page's ``caps`` / guard read

    @cached_property
    def tournament(self) -> Tournament:
        return get_object_or_404(Tournament, slug=self.kwargs.get("slug"))

    def ensure_visible(self, request) -> None:
        # By slug, not ``self.tournament``: a missing slug must answer like a private one.
        visible = tournaments_visible_to(request.user, request)
        tournament = visible.filter(slug=self.kwargs.get("slug")).first()
        if tournament is None:
            raise not_shown(request)
        self.__dict__["tournament"] = tournament

    @cached_property
    def staff(self) -> StaffSnapshot:
        """The caller's roles here, loaded once per request (see ``core.scopes``)."""
        return staff_snapshot(self.request.user, self.tournament, request=self.request)

    @cached_property
    def has_staff_role(self) -> bool:
        """Any staff seat here: a role, a linked referee, or an approved volunteer with this
        account."""
        user = self.request.user
        if self.staff.has_role:
            return True
        if not user.is_authenticated:
            return False
        return (
            is_linked_referee(user, self.tournament.slug)
            or self.tournament.people.filter(user=user, status=Person.Status.APPROVED).exists()
        )

    @cached_property
    def public_caller(self) -> bool:
        """No role or link here (``core.scopes.is_linked_to``): the caller is the public, who
        opens only ``PUBLIC_PAGES``."""
        return not is_linked_to(self.request.user, self.tournament.slug, request=self.request)

    def url_kwargs(self) -> dict:
        return {"slug": self.tournament.slug}

    def url(self, name: str, **kwargs) -> str:
        """``reverse(name)`` with the scope kwargs pre-filled."""
        return reverse(name, kwargs={**self.url_kwargs(), **kwargs})

    def scope_context(self) -> dict:
        """Scoped rows plus permission flags that only query if a template reads them.

        ``caps`` holds the caller's ``core.roles.Cap`` values in this page's league (else in
        the view's ``capability_sport``, else anywhere in the tournament):
        ``{% if "league.configure" in caps %}``.
        """
        league = self.league if isinstance(self, LeagueScopedMixin) else None
        sport = self.capability_sport
        return {
            "tournament": self.tournament,
            "caps": SimpleLazyObject(lambda: self.staff.caps(league, sport)),
        }

    def get_context_data(self, **kwargs):
        parent = getattr(super(), "get_context_data", None)
        ctx = parent(**kwargs) if parent else dict(kwargs)
        for key, value in self.scope_context().items():
            ctx.setdefault(key, value)
        return ctx


class LeagueScopedMixin(TournamentScopedMixin):
    """Adds ``self.league`` from the ``abbrev`` URL kwarg (case-insensitive)."""

    @cached_property
    def league(self) -> League:
        abbrev = self.kwargs.get("abbrev", "")
        return get_object_or_404(League, tournament=self.tournament, abbrev=abbrev.upper())

    def url_kwargs(self) -> dict:
        return {**super().url_kwargs(), "abbrev": self.league.abbrev}

    def scope_context(self) -> dict:
        return {**super().scope_context(), "league": self.league}


class StageScopedMixin(LeagueScopedMixin):
    """Adds ``self.stage`` from the ``pk`` URL kwarg, scoped to the league (tampering 404s)."""

    @cached_property
    def stage(self) -> Stage:
        return get_object_or_404(Stage, pk=self.kwargs.get("pk"), league=self.league)

    def url_kwargs(self) -> dict:
        return {**super().url_kwargs(), "pk": self.stage.pk}

    def scope_context(self) -> dict:
        return {**super().scope_context(), "stage": self.stage}


class SoccerStageMixin:
    """List before ``StageScopedMixin``: stages of other apps (rescue) 404 on soccer-only views."""

    @cached_property
    def stage(self) -> Stage:
        stage = super().stage
        if stage.league_app != "soccer":
            raise Http404
        return stage


_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def archived_response(request, tournament, back_url=None):
    """423 Locked for a write to an archived tournament: JSON for fetch callers, else a page."""
    if wants_json(request):
        return JsonResponse({"ok": False, "reason": "archived"}, status=423)
    ctx = {
        "tournament": tournament,
        "can_edit": Cap.TOURNAMENT_SETTINGS in staff_snapshot(request.user, tournament).caps(),
        "back_url": back_url or reverse("tournament:dashboard", kwargs={"slug": tournament.slug}),
    }
    return render(request, "tournament/archived.html", ctx, status=423)


def archive_lock(view, request, tournament, back_url=None):
    """The 423 for a write through ``view`` to an archived ``tournament``, else ``None``.

    Only a method ``view`` handles counts: anything else stays Django's 405. Mirrors the
    routing of ``View.dispatch`` on purpose, so an unsupported method on an archived
    tournament is not masked as 423. ``allow_when_archived`` opts a view out (see
    ``RoleRequiredMixin``).
    """
    method = request.method.lower()
    if (
        request.method not in _SAFE_METHODS
        and method in view.http_method_names
        and hasattr(view, method)
        and tournament.is_archived
        and not getattr(view, "allow_when_archived", False)
    ):
        return archived_response(request, tournament, back_url)
    return None


def refusing_late_archive(request, dispatch, *args, **kwargs):
    """``dispatch(request, ...)``, with a late archive answered like ``archive_lock``.

    A write re-checks the archive on the tournament row it locks
    (``core.archive.lock_tournament``). An archive that committed after dispatch's check
    raises ``TournamentArchived`` there; by the time it reaches this point its
    transaction has rolled back, so the caller gets the same 423 instead of a 500.
    """
    try:
        return dispatch(request, *args, **kwargs)
    except TournamentArchived as exc:
        return archived_response(request, exc.tournament)


# The tournament pages the public opens (visitors, and accounts with no role or link there):
# URL names of ``PublicOrMemberMixin`` views. Every other such page is for linked people only.
PUBLIC_PAGES = frozenset(
    {
        "tournament:dashboard",
        "tournament:league_detail",
        "tournament:venue_screen",
        "tournament:saved_screen",
        "tournament:show_display",  # the Displays card's Show
        "tournament:public_calendar",  # the read-only calendar's items (core.calendar.public)
        "tournament:team_schedule",  # Find your team
        "tournament:team_follow",  # the team schedule's Follow form
        "tournament:contact",  # the contact form (core.enquiries)
        "soccer:landing",
        "rescue:landing",
        "onstage:landing",
        "soccer:schedule",
        "soccer:league_standings",
        "soccer:next_matches",
        "soccer:league_next_matches",
    }
)


class PublicOrMemberMixin(TournamentScopedMixin):
    """Anyone linked to the tournament (``core.scopes.is_linked_to``); the public too on the
    pages of ``PUBLIC_PAGES``. Any other page answers the public with a 404 (signed out: the
    sign-in page).

    A view that also handles an unsafe method gates it by overriding
    ``check_write_permission`` (raise ``PermissionDenied``/``Http404``). It runs before the
    archive lock, so on an archived tournament a visitor without the role gets the page's
    normal 403/404 and only an authorised writer gets the 423.
    """

    @cached_property
    def public_in_league(self) -> bool:
        """On a league page: a person whose only rights are in another sport's staff roles
        (a rescue committee member on a soccer league) is the public there, as on the league
        page. Referees, volunteers and team contacts stay linked."""
        if not isinstance(self, LeagueScopedMixin):
            return False
        return not self.staff.has_role_in_sport(self.league.league_type) and not (
            has_link_beyond_roles(self.request.user, self.tournament.pk)
        )

    def check_write_permission(self) -> None:
        """Hook: refuse an unsafe method for a caller who may only read. Default: allow."""

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        page = getattr(request.resolver_match, "view_name", None)
        if page not in PUBLIC_PAGES and (self.public_caller or self.public_in_league):
            raise not_shown(request)
        method = request.method.lower()
        if (
            request.method not in _SAFE_METHODS
            and method in self.http_method_names
            and hasattr(self, method)
        ):
            self.check_write_permission()
        if locked := archive_lock(self, request, self.tournament):
            return locked
        return refusing_late_archive(request, super().dispatch, *args, **kwargs)


class RoleRequiredMixin(TournamentScopedMixin):
    """Subclasses supply ``has_required_role``; ``required_role`` names it on the 403 page.

    Also the archive write lock (``archive_lock``): a tournament-scoped write passes
    through here (or ``PublicOrMemberMixin`` / the ``documents.portal.TeamPortalMixin``), so an
    archived tournament refuses it after the role check (outsiders still get
    404/403). A write that finds the archive only on its locked tournament row
    answers the same 423 (``refusing_late_archive``). Only four kinds of view may set
    ``allow_when_archived``: one whose POST writes nothing, ``TournamentArchiveView``,
    whose POST is the archive toggle itself (it must be able to unarchive),
    ``TournamentArchiveDeleteKeptView``, whose POST deletes what an archive kept while
    deleting personal data was switched off, and ``VolunteerDataView``, whose POST only
    withdraws a consent answer there.
    """

    required_role = ""
    allow_when_archived = False

    def has_required_role(self, user, tournament) -> bool:
        raise NotImplementedError

    def permission_denied_message(self) -> str:
        if not self.required_role:
            return ""
        return role_denied_message(self.required_role, self.tournament)

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)
        if not request.user.is_authenticated:
            raise SignInRequired
        if not self.has_required_role(request.user, self.tournament):
            raise PermissionDenied(self.permission_denied_message())
        if locked := archive_lock(self, request, self.tournament):
            return locked
        return refusing_late_archive(request, super().dispatch, *args, **kwargs)


class LoginRequiredVisibleMixin(RoleRequiredMixin):
    def has_required_role(self, user, tournament) -> bool:
        return True


class OwnRecordVisibleMixin(LoginRequiredVisibleMixin):
    """Whoever has a volunteer record at the tournament opens the page, whatever the tournament's
    visibility: a rejected applicant of a private tournament keeps their way to their own data."""

    def ensure_visible(self, request):
        user = request.user
        slug = self.kwargs.get("slug")
        if user.is_authenticated and user.person_records.filter(tournament__slug=slug).exists():
            return
        super().ensure_visible(request)

    def get_context_data(self, **kwargs):
        # The tournament's other pages stay closed to a record holder who cannot see it, so the
        # page links them (checklist, contact form) only when ``sees_tournament``.
        ctx = super().get_context_data(**kwargs)
        ctx["sees_tournament"] = (
            tournaments_visible_to(self.request.user, self.request)
            .filter(pk=self.tournament.pk)
            .exists()
        )
        return ctx


class CapabilityRequiredMixin(RoleRequiredMixin):
    """Gate on a hardcoded capability (``core.roles.Cap``) instead of a role.

    ``required_caps`` is one ``Cap`` for every method, or ``{"GET": cap, "POST": cap}``;
    a method missing from the dict uses ``"GET"`` when safe and ``"POST"`` otherwise.
    The check runs in ``self.league`` when the view resolves one (League/Stage scoped),
    else in ``capability_sport`` (``None``: any sport of the tournament).
    """

    required_caps: Cap | dict[str, Cap] | None = None

    def required_cap(self, method: str) -> Cap:
        caps = self.required_caps
        if caps is None:
            raise ImproperlyConfigured(f"{type(self).__name__} sets no required_caps")
        if not isinstance(caps, dict):
            return caps
        if method in caps:
            return caps[method]
        return caps["GET" if method in ("GET", "HEAD", "OPTIONS") else "POST"]

    def capability_league(self) -> League | None:
        return self.league if isinstance(self, LeagueScopedMixin) else None

    def holds(self, cap: Cap) -> bool:
        return cap in self.staff.caps(self.capability_league(), self.capability_sport)

    def has_required_role(self, user, tournament) -> bool:
        return self.holds(self.required_cap(self.request.method))

    def permission_denied_message(self) -> str:
        cap = self.required_cap(self.request.method)
        league = self.capability_league()
        sport = league.league_type if league is not None else self.capability_sport
        names = list(
            dict.fromkeys(
                shown_role_name(r.label)
                for r in ROLES.values()
                if cap in r.caps and sport in (None, r.sport)
            )
        )
        if not names:
            return role_denied_message("organizers", self.tournament)
        return gettext(
            "This page is only for %(roles)s and organizers of %(tournament)s, its region admins "
            "and site admins."
        ) % {"roles": ", ".join(names), "tournament": self.tournament.name}


def _run_under_tournament_lock(view, request, handler, *args, **kwargs):
    actions = getattr(view, "locked_post_actions", None)
    if actions is not None and request.POST.get("action") not in actions:
        return handler(request, *args, **kwargs)
    if getattr(view, "_tournament_locked", False):
        return handler(request, *args, **kwargs)
    with transaction.atomic():
        try:
            view.tournament = lock_tournament(view.tournament.pk)
        except TournamentArchived as exc:
            return archived_response(request, exc.tournament)
        view._tournament_locked = True
        try:
            return handler(request, *args, **kwargs)
        finally:
            view._tournament_locked = False


def _wrap_locked_post(raw):
    @wraps(raw)
    def wrapped(self, request, *args, **kwargs):
        return _run_under_tournament_lock(
            self, request, lambda req, *a, **kw: raw(self, req, *a, **kw), *args, **kwargs
        )

    wrapped._locks_tournament = True
    return wrapped


class TournamentLockedPostMixin:
    """POST runs under the tournament row lock (``core.archive.lock_tournament``).

    Dispatch's ``archive_lock`` check runs before the lock, so an archive that commits
    in between is only seen on the locked row: it still answers 423, nothing written.

    Subclasses may define either ``locked_post`` or ``post``; ``__init_subclass__`` wraps
    any subclass ``post`` automatically so defining ``post`` can never silently drop the lock.
    """

    locked_post_actions: tuple[str, ...] | None = None

    def __init_subclass__(cls, **kwargs):
        super().__init_subclass__(**kwargs)
        if "post" in cls.__dict__ and not getattr(cls.__dict__["post"], "_locks_tournament", False):
            cls.post = _wrap_locked_post(cls.__dict__["post"])

    def post(self, request, *args, **kwargs):
        handler = getattr(self, "locked_post", None) or super().post
        return _run_under_tournament_lock(self, request, handler, *args, **kwargs)


class SiteAdminRequiredMixin(LoginRequiredMixin, UserPassesTestMixin):
    """Login + ``request.user.is_superuser`` gate for site-wide admin pages."""

    denied_message = gettext_lazy("Only site admins can open this page.")

    def test_func(self):
        return self.request.user.is_superuser

    def handle_no_permission(self):
        if self.request.user.is_authenticated:
            raise SiteAdminDenied(self.denied_message)
        return super().handle_no_permission()


class RegionAdminRequiredMixin(LoginRequiredMixin):
    """Superusers and admins of at least one region (tournament creation)."""

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if (
            user.is_authenticated
            and not user.is_superuser
            and not RegionAdmin.objects.filter(user=user).exists()
        ):
            raise RegionAdminDenied(
                gettext("Only region admins and site admins can create tournaments.")
            )
        return super().dispatch(request, *args, **kwargs)

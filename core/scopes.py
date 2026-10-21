"""Tournament permission predicates and composable (unordered) visibility querysets."""

from collections.abc import Iterable
from dataclasses import dataclass

from django.contrib.auth.models import AnonymousUser
from django.db.models import Q, QuerySet

from core.models import (
    League,
    Region,
    RegionAdmin,
    StaffGrant,
    Tournament,
    TournamentMembership,
    User,
)
from core.roles import REVIEWER_ROLE, ROLES, WORK_CAPS, Cap, Role, Sport, editor_caps

_EDIT_ROLES = [TournamentMembership.Role.HOST, TournamentMembership.Role.EDITOR]


def _resolve_principal(user_or_token) -> User | None:
    """The active ``User``, or None for anonymous / inactive callers."""
    if user_or_token is None or isinstance(user_or_token, AnonymousUser):
        return None
    if isinstance(user_or_token, User):
        return user_or_token if user_or_token.is_active else None
    # Loud on purpose: an unknown principal type must never be treated as "no access".
    raise NotImplementedError(f"Unsupported principal type {type(user_or_token).__name__}")


def _admin_regions(user):
    return RegionAdmin.objects.filter(user=user).values("region")


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.filter(is_public=True)
    if user.is_superuser:
        return Tournament.objects.all()
    member_of = TournamentMembership.objects.filter(user=user).values("tournament")
    granted = StaffGrant.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(
        Q(is_public=True)
        | Q(region__in=_admin_regions(user))
        | Q(pk__in=member_of)
        | Q(pk__in=granted)
        | Q(pk__in=_reviewer_tournaments(user))
        | Q(pk__in=_referee_tournaments(user))
    )


def _reviewer_tournaments(user):
    from rescue.models import RescueDocumentReviewer

    return RescueDocumentReviewer.objects.filter(user=user).values("league__tournament")


def _referee_tournaments(user):
    # Visibility only: a linked referee reaches "My matches"; internal data stays capability-gated.
    from soccer.models import Referee

    return Referee.objects.filter(user=user).values("tournament")


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    # Roles are filtered explicitly so a future non-editing role never gains edit rights here.
    member_of = TournamentMembership.objects.filter(user=user, role__in=_EDIT_ROLES)
    member_of = member_of.values("tournament")
    return Tournament.objects.filter(Q(region__in=_admin_regions(user)) | Q(pk__in=member_of))


def _is_admin_of(user: User, region_id) -> bool:
    return user.is_superuser or RegionAdmin.objects.filter(user=user, region_id=region_id).exists()


def _has_role(user_or_token, tournament: Tournament, roles: Iterable[str]) -> bool:
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    # region_id avoids the lazy FK fetch; this runs on every request.
    if _is_admin_of(user, tournament.region_id):
        return True
    memberships = TournamentMembership.objects.filter(user=user, tournament=tournament)
    return memberships.filter(role__in=roles).exists()


def can_edit_tournament(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin or host."""
    return _has_role(user_or_token, tournament, [TournamentMembership.Role.HOST])


def can_enter_results(user_or_token, tournament: Tournament) -> bool:
    """Site admin, region admin, host or editor."""
    return _has_role(user_or_token, tournament, _EDIT_ROLES)


def can_manage_members(user_or_token, tournament: Tournament) -> bool:
    return can_edit_tournament(user_or_token, tournament)


def can_create_tournament_in_region(user_or_token, region: Region) -> bool:
    user = _resolve_principal(user_or_token)
    return user is not None and _is_admin_of(user, region.pk)


# ---------------------------------------------------------------------------
# Capabilities (core.roles): the guard every staff page uses.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StaffSnapshot:
    """Everything that decides a caller's capabilities in one tournament.

    Loaded once (:func:`staff_snapshot`), then answered in Python for any league.
    """

    everything: bool = False  # site admin, region admin or host
    editor: bool = False  # legacy tournament-wide EDITOR
    grants: tuple[tuple[str, int | None], ...] = ()  # (role key, league id or None)
    reviewed: frozenset[int] = frozenset()  # league ids with a RescueDocumentReviewer row

    def caps(
        self, league: League | None = None, sport: str | None = None, *, sport_wide: bool = False
    ) -> frozenset[Cap]:
        """Capabilities in ``league`` (or anywhere in ``sport``, or anywhere at all).

        ``sport_wide`` counts only grants covering every league of the sport: the rule for
        tournament-wide objects (rescue rounds and fields, the referee roster), which a
        one-league grant must not change for the other leagues.
        """
        if self.everything:
            return frozenset(Cap)
        if league is not None:
            sport = league.league_type
        caps = set(editor_caps(sport)) if self.editor else set()
        for role_key, league_id in self.grants:
            role = ROLES.get(role_key)
            if role is None or (sport is not None and role.sport != sport):
                continue
            if league_id is not None and sport_wide:
                continue
            if league is None or league_id is None or league_id == league.pk:
                caps |= role.caps
        if league is not None:
            reviews = league.pk in self.reviewed
        else:
            reviews = bool(self.reviewed) and sport in (None, Sport.RESCUE)
        if reviews:
            caps |= ROLES[REVIEWER_ROLE].caps
        return frozenset(caps)

    @property
    def scoped(self) -> bool:
        """A staff role holder without host or editor rights: sees only their own pages."""
        return not self.everything and not self.editor and bool(self.grants or self.reviewed)

    def works_in(self, league: League) -> bool:
        """Whether ``league`` is part of the caller's work (``core.roles.WORK_CAPS``)."""
        return bool(self.caps(league) & WORK_CAPS)

    def role_labels(self) -> list[str]:
        keys = {role_key for role_key, _ in self.grants}
        if self.reviewed:
            keys.add(REVIEWER_ROLE)
        return [role.label for key, role in ROLES.items() if key in keys]


_NOBODY = StaffSnapshot()
_EVERYTHING = StaffSnapshot(everything=True)


def staff_snapshot(
    user_or_token,
    tournament: Tournament | None = None,
    *,
    slug: str | None = None,
    is_admin: bool | None = None,
    membership_role: str | None = None,
    with_reviews: bool = True,
) -> StaffSnapshot:
    """Load the caller's snapshot for ``tournament`` (or the tournament with ``slug``).

    Callers that already know ``is_admin`` and ``membership_role`` (the sidebar) pass
    them to save the queries; then ``membership_role=None`` means "no membership".
    ``with_reviews=False`` skips the reviewer lookup (no rescue league to review in).
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return _NOBODY
    where = {"tournament": tournament} if tournament is not None else {"tournament__slug": slug}
    if is_admin is None:
        if tournament is None:
            raise ValueError("staff_snapshot(slug=...) needs is_admin and membership_role")
        is_admin = _is_admin_of(user, tournament.region_id)
        membership_role = (
            TournamentMembership.objects.filter(user=user, **where)
            .values_list("role", flat=True)
            .first()
        )
    if is_admin or membership_role == TournamentMembership.Role.HOST:
        return _EVERYTHING
    return StaffSnapshot(
        editor=membership_role == TournamentMembership.Role.EDITOR,
        grants=tuple(
            StaffGrant.objects.filter(user=user, **where).values_list("role", "league_id")
        ),
        reviewed=_reviewed_leagues(user, **where) if with_reviews else frozenset(),
    )


def _reviewed_leagues(user: User, **where) -> frozenset[int]:
    from rescue.models import RescueDocumentReviewer

    where = {f"league__{key}": value for key, value in where.items()}
    return frozenset(
        RescueDocumentReviewer.objects.filter(user=user, **where).values_list(
            "league_id", flat=True
        )
    )


def can(
    user_or_token,
    tournament: Tournament,
    cap: Cap,
    *,
    league: League | None = None,
    sport: str | None = None,
) -> bool:
    """Whether the caller holds ``cap`` in ``league`` (or anywhere in ``sport``, or
    anywhere in the tournament when neither is given).

    Site/region admins and hosts hold everything; the legacy EDITOR holds
    ``editor_caps(sport)``; everyone else needs a matching staff grant.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if _is_admin_of(user, tournament.region_id):
        return True
    role = (
        TournamentMembership.objects.filter(user=user, tournament=tournament)
        .values_list("role", flat=True)
        .first()
    )
    if role == TournamentMembership.Role.HOST:
        return True
    if league is not None:
        sport = league.league_type
    if role == TournamentMembership.Role.EDITOR and cap in editor_caps(sport):
        return True
    # Only now pay for the grant lookups (the common host/editor paths stop above).
    snapshot = staff_snapshot(
        user,
        tournament,
        is_admin=False,
        membership_role=role,
        with_reviews=cap in ROLES[REVIEWER_ROLE].caps,
    )
    return cap in snapshot.caps(league, sport)


def leagues_with(user_or_token, tournament: Tournament, cap: Cap) -> QuerySet[League]:
    """The tournament's leagues in which the caller holds ``cap``."""
    leagues = League.objects.filter(tournament=tournament)
    snapshot = staff_snapshot(user_or_token, tournament)
    if snapshot.everything:
        return leagues
    ids = [lg.pk for lg in leagues if cap in snapshot.caps(lg)]
    return leagues.filter(pk__in=ids)


def caps_in(
    user_or_token, tournament: Tournament, *, league: League | None = None
) -> frozenset[Cap]:
    """Every capability :func:`can` would grant (in ``league``, or anywhere): for templates."""
    return staff_snapshot(user_or_token, tournament).caps(league)


# ---------------------------------------------------------------------------
# Who may grant which role where (Users & roles panel).
# ---------------------------------------------------------------------------


def grantable_scopes(user_or_token, tournament: Tournament) -> dict[str, list[League | None]]:
    """``{role_key: [None (sport-wide) and/or leagues]}`` the caller may grant and revoke.

    Hosts and admins: every role, sport-wide or any league of its sport.
    Committee members: the non-committee roles of their sport, sport-wide only if their
    own committee grant is sport-wide, else only in the leagues they chair.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return {}
    leagues = list(League.objects.filter(tournament=tournament).order_by("order", "name"))

    def scopes_for(role: Role, sport_wide: bool, league_ids: set[int] | None):
        own = [lg for lg in leagues if lg.league_type == role.sport]
        if league_ids is not None:
            own = [lg for lg in own if lg.pk in league_ids]
        return ([None] if sport_wide and not role.league_only else []) + own

    if staff_snapshot(user, tournament).everything:
        result = {key: scopes_for(role, True, None) for key, role in ROLES.items()}
        return {k: v for k, v in result.items() if v}

    chairs = StaffGrant.objects.filter(
        user=user,
        tournament=tournament,
        role__in=[r.key for r in ROLES.values() if r.committee and Cap.STAFF_GRANT in r.caps],
    )
    result: dict[str, list[League | None]] = {}
    for grant in chairs:
        sport = ROLES[grant.role].sport
        sport_wide = grant.league_id is None
        for key, role in ROLES.items():
            if role.sport != sport or role.committee:
                continue
            options = scopes_for(role, sport_wide, None if sport_wide else {grant.league_id})
            merged = result.setdefault(key, [])
            merged.extend(o for o in options if o not in merged)
    return {k: v for k, v in result.items() if v}


def can_grant(user_or_token, tournament: Tournament, role_key: str, league: League | None) -> bool:
    return league in grantable_scopes(user_or_token, tournament).get(role_key, [])

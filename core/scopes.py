"""Tournament permission predicates and composable (unordered) visibility querysets."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field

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
from core.roles import (
    RESCUE_GROUP_OF,
    RESCUE_GROUPS,
    REVIEWER_ROLE,
    ROLES,
    WORK_CAPS,
    Cap,
    Role,
    Sport,
)

_EDIT_ROLES = [TournamentMembership.Role.HOST]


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
    # Roles are filtered explicitly so a future non-host membership never gains edit rights.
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
    """Site admin, region admin, host, or a staff role that enters results somewhere."""
    return can(user_or_token, tournament, Cap.RESULTS_ENTER)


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
    # (role key, league id or None, rescue sub-league group or "")
    grants: tuple[tuple[str, int | None, str], ...] = ()
    reviewed: frozenset[int] = frozenset()  # league ids with a RescueDocumentReviewer row
    league_groups: Mapping[int, str] = field(default_factory=dict)  # league id -> group

    def caps(
        self, league: League | None = None, sport: str | None = None, *, sport_wide: bool = False
    ) -> frozenset[Cap]:
        """Capabilities in ``league`` (or anywhere in ``sport``, or anywhere at all).

        ``sport_wide`` counts only grants covering every league of the sport: the rule for
        tournament-wide objects (rescue rounds and fields, the referee roster), which a
        narrower grant must not change for the other leagues.
        """
        if self.everything:
            return frozenset(Cap)
        if league is not None:
            sport = league.league_type
        caps: set[Cap] = set()
        for role_key, league_id, group in self.grants:
            role = ROLES.get(role_key)
            if role is None or (sport is not None and role.sport != sport):
                continue
            narrowed = league_id is not None or bool(group)
            if sport_wide and narrowed:
                continue
            if (
                league is None
                or not narrowed
                or league_id == league.pk
                or (group and self.league_groups.get(league.pk) == group)
            ):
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
        """A staff role holder without host rights: sees only their own pages."""
        return not self.everything and bool(self.grants or self.reviewed)

    def works_in(self, league: League) -> bool:
        """Whether ``league`` is part of the caller's work (``core.roles.WORK_CAPS``)."""
        return bool(self.caps(league) & WORK_CAPS)

    def role_labels(self) -> list[str]:
        keys = {role_key for role_key, *_ in self.grants}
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
    grants = tuple(
        StaffGrant.objects.filter(user=user, **where).values_list("role", "league_id", "subleague")
    )
    return StaffSnapshot(
        grants=grants,
        reviewed=_reviewed_leagues(user, **where) if with_reviews else frozenset(),
        league_groups=rescue_league_groups(**where) if any(g for *_, g in grants) else {},
    )


def rescue_league_groups(**where) -> dict[int, str]:
    """``{league id: sub-league group}`` for the rescue leagues of one tournament.

    ``where`` is ``tournament=…`` or ``tournament__slug=…``.
    """
    from rescue.models import RescueLeagueConfig

    where = {f"league__{key}": value for key, value in where.items()}
    return {
        league_id: RESCUE_GROUP_OF[subleague]
        for league_id, subleague in RescueLeagueConfig.objects.filter(**where).values_list(
            "league_id", "subleague"
        )
        if subleague in RESCUE_GROUP_OF
    }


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

    Site/region admins and hosts hold everything; everyone else needs a matching
    staff grant.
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
    # Only now pay for the grant lookups (the common host path stops above).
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


@dataclass(frozen=True)
class GrantScope:
    """Where one grant applies: a whole sport, a rescue sub-league group or one league."""

    league: League | None = None
    group: str = ""  # core.roles.RESCUE_GROUPS key

    @property
    def value(self) -> str:
        """Form value after ``role|``: ``*``, ``g:<group>`` or the league pk."""
        if self.league is not None:
            return str(self.league.pk)
        return f"g:{self.group}" if self.group else "*"

    def label(self, role: Role) -> str:
        if self.league is not None:
            return f"{self.league.abbrev} · {self.league.name}"
        if self.group:
            return f"All {RESCUE_GROUPS[self.group]} leagues"
        return f"All {role.sport.value.title()} leagues"


SPORT_WIDE = GrantScope()


def grantable_scopes(user_or_token, tournament: Tournament) -> dict[str, list[GrantScope]]:
    """``{role_key: [GrantScope, …]}`` the caller may grant and revoke.

    Hosts and admins: every role, for its whole sport, any rescue sub-league group
    present in the tournament, or any league of its sport (where the role allows it).
    Committee members: the non-committee roles of their sport within their own scope:
    a sport-wide chair everywhere, a sub-league chair in that group and its leagues,
    a one-league chair in that league only.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return {}
    leagues = list(League.objects.filter(tournament=tournament).order_by("order", "name"))
    groups = rescue_league_groups(tournament=tournament)

    def scopes_for(role: Role, chair: GrantScope) -> list[GrantScope]:
        own = [lg for lg in leagues if lg.league_type == role.sport]
        if chair.league is not None:
            own = [lg for lg in own if lg.pk == chair.league.pk]
        elif chair.group:
            own = [lg for lg in own if groups.get(lg.pk) == chair.group]
        options = [SPORT_WIDE] if chair == SPORT_WIDE else []
        if role.sport == Sport.RESCUE and chair.league is None:
            present = {groups.get(lg.pk) for lg in own}
            options += [GrantScope(group=g) for g in RESCUE_GROUPS if g in present]
        if role.league_grants:
            options += [GrantScope(league=lg) for lg in own]
        return options

    if staff_snapshot(user, tournament).everything:
        result = {key: scopes_for(role, SPORT_WIDE) for key, role in ROLES.items()}
        return {k: v for k, v in result.items() if v}

    chairs = StaffGrant.objects.filter(
        user=user,
        tournament=tournament,
        role__in=[r.key for r in ROLES.values() if r.committee and Cap.STAFF_GRANT in r.caps],
    ).select_related("league")
    result: dict[str, list[GrantScope]] = {}
    for grant in chairs:
        sport = ROLES[grant.role].sport
        chair = GrantScope(league=grant.league, group=grant.subleague)
        for key, role in ROLES.items():
            if role.sport != sport or role.committee:
                continue
            merged = result.setdefault(key, [])
            merged.extend(o for o in scopes_for(role, chair) if o not in merged)
    return {k: v for k, v in result.items() if v}


def can_grant(user_or_token, tournament: Tournament, role_key: str, scope: GrantScope) -> bool:
    return scope in grantable_scopes(user_or_token, tournament).get(role_key, [])

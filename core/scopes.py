"""Tournament permission predicates and composable (unordered) visibility querysets."""

from dataclasses import dataclass

from django.contrib.auth.models import AnonymousUser
from django.db.models import F, Q, QuerySet

from core.models import (
    League,
    OrganizerRequest,
    RegionAdmin,
    StaffGrant,
    TeamContact,
    Tournament,
    TournamentMembership,
    User,
    Volunteer,
    VolunteerRequest,
)
from core.regions import RCJ_REGIONS
from core.roles import (
    REVIEWER_CAPS,
    REVIEWER_ROLE_KEYS,
    REVIEWER_ROLES,
    ROLES,
    Cap,
    Role,
)

_COMMITTEE_KEYS = frozenset(key for key, role in ROLES.items() if role.committee)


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


TEAM_CONTACT_ROLE = "Team contact"  # the pill label of a team contact link


def _own_sources(user: User) -> list[tuple[QuerySet, str | None]]:
    """The caller's links to tournaments: ``(rows with "tid", pill label)``. A ``None``
    label means the row's ``role`` names it (staff grants)."""
    from documents.models import Reviewer
    from soccer.models import Referee

    sources = [
        (
            TournamentMembership.objects.filter(
                user=user, role=TournamentMembership.Role.HOST
            ).values(tid=F("tournament")),
            "Host",
        ),
        (StaffGrant.objects.filter(user=user).values("role", tid=F("tournament")), None),
        (Reviewer.objects.filter(user=user).values(tid=F("league__tournament")), "Reviewer"),
        (Referee.objects.filter(user=user).values(tid=F("tournament")), "Referee"),
        (Volunteer.objects.filter(user=user).values(tid=F("tournament")), "Volunteer"),
        (
            VolunteerRequest.objects.filter(
                user=user, status=VolunteerRequest.Status.PENDING
            ).values(tid=F("tournament")),
            "Request pending",
        ),
    ]
    if user.email:
        contacts = TeamContact.objects.filter(email__iexact=user.email)
        sources.append((contacts.values(tid=F("team__league__tournament")), TEAM_CONTACT_ROLE))
    return sources


def _own_q(user: User) -> Q:
    own = Q()
    for rows, _label in _own_sources(user):
        own |= Q(pk__in=rows.values("tid"))
    return own


def is_linked_to(user_or_token, slug: str) -> bool:
    """The caller would see tournament ``slug`` were it private: a link (host, staff grant
    (committee included), reviewer, referee, volunteer, team contact or a pending volunteer
    request; admin rights alone are no link), an admin of its region or a site admin. Everyone
    else is the public there."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    if user.is_superuser:
        return True
    return Tournament.objects.filter(
        Q(region__in=_admin_regions(user)) | _own_q(user), slug=slug
    ).exists()


def has_link_beyond_roles(user_or_token, tournament_pk: int) -> bool:
    """A link that is no staff seat: referee, volunteer (or pending request) or team contact.

    Host, staff-grant and reviewer rows are left out: they are rights in a sport, which
    :meth:`StaffSnapshot.has_role_in_sport` answers per league. One query.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    other = Q()
    for rows, label in _own_sources(user):
        if label not in (None, "Host", "Reviewer"):
            other |= Q(pk__in=rows.values("tid"))
    return Tournament.objects.filter(other, pk=tournament_pk).exists()


def _grant_label(role_key: str) -> str:
    role = ROLES.get(role_key)
    if role is None:
        return role_key
    if role_key in REVIEWER_ROLE_KEYS:
        return "Reviewer"
    return role.label if role.committee else role.display_label


def own_tournament_roles(user_or_token) -> dict[int, list[str]]:
    """``{tournament_id: [pill labels]}`` of the tournaments the caller is linked to
    (:func:`is_linked_to`), e.g. ``["Host"]``,
    ``["Soccer committee", "Referee"]``."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return {}
    roles: dict[int, list[str]] = {}
    for rows, label in _own_sources(user):
        for row in rows:
            labels = roles.setdefault(row["tid"], [])
            text = label or _grant_label(row["role"])
            if text not in labels:
                labels.append(text)
    return roles


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Public tournaments, plus the caller's own (linked, :func:`is_linked_to`), their
    regions' (region admins) or every one (site admins).

    A private tournament the caller has no link to answers 404, as for a visitor.
    Internal pages stay behind capabilities (``staff_snapshot``).
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.filter(is_public=True)
    if user.is_superuser:
        return Tournament.objects.all()
    return Tournament.objects.filter(
        Q(is_public=True) | Q(region__in=_admin_regions(user)) | _own_q(user)
    )


def user_is_committee_anywhere(user_or_token) -> bool:
    """Committee or above in some tournament: site admin, region admin, host or a
    committee grant. Everyone else gets the low-role view."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    return (
        user.is_superuser
        or RegionAdmin.objects.filter(user=user).exists()
        or TournamentMembership.objects.filter(
            user=user, role=TournamentMembership.Role.HOST
        ).exists()
        or StaffGrant.objects.filter(user=user, role__in=_COMMITTEE_KEYS).exists()
    )


def tournaments_editable_by(user_or_token) -> QuerySet[Tournament]:
    user = _resolve_principal(user_or_token)
    if user is None:
        return Tournament.objects.none()
    if user.is_superuser:
        return Tournament.objects.all()
    # Membership is host-only, so any membership grants edit rights.
    member_of = TournamentMembership.objects.filter(user=user).values("tournament")
    return Tournament.objects.filter(Q(region__in=_admin_regions(user)) | Q(pk__in=member_of))


def _is_admin_of(user: User, region: str) -> bool:
    return user.is_superuser or RegionAdmin.objects.filter(user=user, region=region).exists()


def can_create_tournament_in_region(user_or_token, region: str) -> bool:
    """``region`` is a slug from ``core.regions``."""
    user = _resolve_principal(user_or_token)
    return user is not None and _is_admin_of(user, region)


def can_create_tournaments(user_or_token) -> bool:
    """Site admin, or admin of at least one region."""
    user = _resolve_principal(user_or_token)
    return user is not None and (
        user.is_superuser or RegionAdmin.objects.filter(user=user).exists()
    )


def regions_administered_by(user_or_token) -> list[str]:
    """Region slugs the caller may decide requests for (every region for a site admin)."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return []
    if user.is_superuser:
        return [r.slug for r in RCJ_REGIONS]
    return list(_admin_regions(user).values_list("region", flat=True))


def reviewable_requests(user_or_token) -> QuerySet[OrganizerRequest]:
    """Pending organizer requests the caller may approve or decline."""
    return OrganizerRequest.objects.filter(
        status=OrganizerRequest.Status.PENDING,
        region__in=regions_administered_by(user_or_token),
    ).select_related("requester")


# ---------------------------------------------------------------------------
# Capabilities (core.roles): the guard every staff page uses.
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class StaffSnapshot:
    """Everything that decides a caller's capabilities in one tournament.

    Loaded once (:func:`staff_snapshot`), then answered in Python for any league.
    """

    everything: bool = False  # site admin, region admin or host
    grants: frozenset[str] = frozenset()  # role keys
    reviewed: frozenset[int] = frozenset()  # league ids with a Reviewer row
    reviewed_sports: frozenset[str] = frozenset()  # the sports of those leagues

    def caps(self, league: League | None = None, sport: str | None = None) -> frozenset[Cap]:
        """Capabilities in ``league`` (or anywhere in ``sport``, or anywhere at all)."""
        if self.everything:
            return frozenset(Cap)
        if league is not None:
            sport = league.league_type
        caps: set[Cap] = set()
        for role_key in self.grants:
            role = ROLES.get(role_key)
            if role is not None and (sport is None or role.sport == sport):
                caps |= role.caps
        if league is not None:
            reviews = league.pk in self.reviewed
        else:
            reviews = bool(self.reviewed) and (sport is None or sport in self.reviewed_sports)
        if reviews:
            caps |= REVIEWER_CAPS
        return frozenset(caps)

    def has_role_in_sport(self, sport: str) -> bool:
        """Admin or host, or a role grant or reviewer row of ``sport``."""
        return (
            self.everything
            or sport in self.reviewed_sports
            or any(
                (role := ROLES.get(key)) is not None and role.sport == sport for key in self.grants
            )
        )

    @property
    def has_role(self) -> bool:
        """Any staff seat here: admin, host, a role grant or a reviewer row (not referees)."""
        return self.everything or bool(self.grants) or bool(self.reviewed)

    def role_labels(self) -> list[str]:
        keys = set(self.grants)
        keys |= {REVIEWER_ROLES[s] for s in self.reviewed_sports if s in REVIEWER_ROLES}
        return [role.label for key, role in ROLES.items() if key in keys]


_NOBODY = StaffSnapshot()
_EVERYTHING = StaffSnapshot(everything=True)


def is_below_committee(snapshot: StaffSnapshot) -> bool:
    """Neither host nor admin here (``everything``) nor on a committee: the low-role view."""
    return not snapshot.everything and not (snapshot.grants & _COMMITTEE_KEYS)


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
        is_admin = _is_admin_of(user, tournament.region)
        membership_role = (
            TournamentMembership.objects.filter(user=user, **where)
            .values_list("role", flat=True)
            .first()
        )
    if is_admin or membership_role == TournamentMembership.Role.HOST:
        return _EVERYTHING
    return StaffSnapshot(
        grants=frozenset(
            StaffGrant.objects.filter(user=user, **where).values_list("role", flat=True)
        ),
        **(_reviewed_leagues(user, **where) if with_reviews else {}),
    )


def _reviewed_leagues(user: User, **where) -> dict:
    from documents.models import Reviewer

    where = {f"league__{key}": value for key, value in where.items()}
    rows = list(
        Reviewer.objects.filter(user=user, **where).values_list("league_id", "league__league_type")
    )
    return {
        "reviewed": frozenset(pk for pk, _ in rows),
        "reviewed_sports": frozenset(sport for _, sport in rows),
    }


def can(
    user_or_token,
    tournament: Tournament,
    cap: Cap,
    *,
    league: League | None = None,
    sport: str | None = None,
) -> bool:
    """Whether the caller holds ``cap`` in ``league`` (or anywhere in ``sport``, or
    anywhere in the tournament when neither is given)."""
    snapshot = staff_snapshot(user_or_token, tournament, with_reviews=cap in REVIEWER_CAPS)
    return cap in snapshot.caps(league, sport)


def leagues_for(
    user_or_token, tournament: Tournament, cap: Cap, sport: str | None = None
) -> QuerySet[League]:
    """The tournament's leagues (of ``sport`` if given) in which the caller holds ``cap``.

    Hosts and site admins hold every capability, so they get every league. A reviewer cap
    (``REVIEWER_CAPS``) also looks up the caller's reviewer rows, as ``can`` does."""
    leagues = League.objects.filter(tournament=tournament)
    if sport:
        leagues = leagues.filter(league_type=sport)
    snapshot = staff_snapshot(user_or_token, tournament, with_reviews=cap in REVIEWER_CAPS)
    if snapshot.everything:
        return leagues
    return leagues.filter(pk__in=[lg.pk for lg in leagues if cap in snapshot.caps(lg)])


# ---------------------------------------------------------------------------
# Who may grant which role (Users & roles panel).
# ---------------------------------------------------------------------------


def _chair_sports(user: User, tournament: Tournament) -> set[str]:
    """Sports in which ``user`` sits on the committee."""
    return {
        ROLES[key].sport
        for key in StaffGrant.objects.filter(
            user=user,
            tournament=tournament,
            role__in=[r.key for r in ROLES.values() if r.committee],
        ).values_list("role", flat=True)
    }


def grantable_roles(user_or_token, tournament: Tournament) -> list[Role]:
    """The roles the caller may grant and revoke.

    Hosts and admins: every role. A committee member: the non-committee roles of their
    sport.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return []
    if staff_snapshot(user, tournament).everything:
        return list(ROLES.values())
    chair_sports = _chair_sports(user, tournament)
    return [r for r in ROLES.values() if r.sport in chair_sports and not r.committee]


def is_linked_referee(user, slug: str) -> bool:
    """Whether ``user`` is linked to a Referee of the tournament ``slug``.

    Remembered on the user object, so the view and the nav context processor share one query.
    """
    from soccer.models import Referee

    cache = user.__dict__.setdefault("_linked_referee", {})
    if slug not in cache:
        cache[slug] = Referee.objects.filter(tournament__slug=slug, user=user).exists()
    return cache[slug]

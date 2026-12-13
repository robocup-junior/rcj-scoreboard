"""Tournament permission predicates and composable (unordered) visibility querysets."""

from dataclasses import dataclass

from django.contrib.auth.models import AnonymousUser
from django.db.models import F, Q, QuerySet

from core.models import (
    League,
    OrganizerRequest,
    RegionAdmin,
    TeamContact,
    Tournament,
    TournamentMembership,
    User,
)
from core.people.models import Person
from core.people.service import held_permissions
from core.regions import RCJ_REGIONS
from core.roles import (
    REVIEWER_CAPS,
    REVIEWER_ROLE_KEYS,
    REVIEWER_ROLES,
    ROLES,
    Cap,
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
    label means the row's ``permission`` names it (roles that give a permission)."""
    from documents.models import Reviewer
    from soccer.models import Referee

    approved = Person.objects.filter(user=user, status=Person.Status.APPROVED)
    sources = [
        (
            TournamentMembership.objects.filter(
                user=user, role=TournamentMembership.Role.HOST
            ).values(tid=F("tournament")),
            "Organizer",
        ),
        (
            held_permissions(person__user=user).values(
                permission=F("role__permission"), tid=F("person__tournament")
            ),
            None,
        ),
        (Reviewer.objects.filter(user=user).values(tid=F("league__tournament")), "Reviewer"),
        (
            Referee.objects.filter(person__user=user, person__status=Person.Status.APPROVED).values(
                tid=F("tournament")
            ),
            "Referee",
        ),
        # An approved person who is no referee and holds a role giving no permission (other
        # roles they hold do not take that away) or no role giving one.
        (
            approved.filter(referee__isnull=True)
            .filter(
                Q(assignments__role__permission="", assignments__role__is_referee=False)
                | ~Q(assignments__role__permission__gt="")
            )
            .values(tid=F("tournament")),
            "Volunteer",
        ),
        (
            Person.objects.filter(
                user=user, status__in=(Person.Status.APPLIED, Person.Status.HELD)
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


def linked_tournaments(user_or_token) -> QuerySet[Tournament]:
    """The tournaments the caller is linked to (the links of :func:`is_linked_to`; admin
    rights alone are no link), in one query."""
    user = _resolve_principal(user_or_token)
    return Tournament.objects.filter(_own_q(user)) if user else Tournament.objects.none()


def is_linked_to(user_or_token, slug: str) -> bool:
    """The caller would see tournament ``slug`` were it private: a link (host, a role with a
    permission (committee included), reviewer, referee, volunteer, team contact or a pending
    volunteer application; admin rights alone are no link), an admin of its region or a site admin. Everyone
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

    Host, permission-role and reviewer rows are left out: they are rights in a sport, which
    :meth:`StaffSnapshot.has_role_in_sport` answers per league. One query.
    """
    user = _resolve_principal(user_or_token)
    if user is None:
        return False
    other = Q()
    for rows, label in _own_sources(user):
        if label not in (None, "Organizer", "Reviewer"):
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
    (:func:`is_linked_to`), e.g. ``["Organizer"]``,
    ``["Soccer: League organizer", "Referee"]``."""
    user = _resolve_principal(user_or_token)
    if user is None:
        return {}
    roles: dict[int, list[str]] = {}
    for rows, label in _own_sources(user):
        for row in rows:
            labels = roles.setdefault(row["tid"], [])
            text = label or _grant_label(row["permission"])
            if text not in labels:
                labels.append(text)
    return roles


def tournaments_visible_to(user_or_token) -> QuerySet[Tournament]:
    """Public tournaments, plus the caller's own (linked, :func:`is_linked_to`), their
    regions' (region admins) or every one (site admins).

    A private tournament the caller has no link to answers 404 (signed out: the sign-in page).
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
        or held_permissions(person__user=user, role__permission__in=_COMMITTEE_KEYS)
        .filter(Q(limited=False) | Q(leagues__isnull=False))
        .exists()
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
    grants: frozenset[str] = frozenset()  # permission keys of their unlimited roles
    league_grants: frozenset[tuple[int, str]] = frozenset()  # (league id, key) of limited roles
    reviewed: frozenset[int] = frozenset()  # league ids with a Reviewer row
    reviewed_sports: frozenset[str] = frozenset()  # the sports of those leagues

    @property
    def held_keys(self) -> frozenset[str]:
        """Every permission key they hold, unlimited or limited to some leagues."""
        return self.grants | {key for _, key in self.league_grants}

    def caps(self, league: League | None = None, sport: str | None = None) -> frozenset[Cap]:
        """Capabilities in ``league`` (or anywhere in ``sport``, or anywhere at all). A role
        limited to some leagues counts only in those leagues."""
        if self.everything:
            return frozenset(Cap)
        keys = self.grants
        if league is not None:
            sport = league.league_type
            keys |= {key for league_id, key in self.league_grants if league_id == league.pk}
        caps: set[Cap] = set()
        for role_key in keys:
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
                (role := ROLES.get(key)) is not None and role.sport == sport
                for key in self.held_keys
            )
        )

    @property
    def has_role(self) -> bool:
        """Any staff seat here: admin, host, a role grant or a reviewer row (not referees)."""
        return self.everything or bool(self.held_keys) or bool(self.reviewed)

    def role_labels(self, names: dict[str, str] | None = None) -> list[str]:
        """The caller's roles here, by ``names`` (``core.people.service.role_names``: what each is
        called in the tournament) when given, else by their label in code."""
        keys = set(self.held_keys)
        keys |= {REVIEWER_ROLES[s] for s in self.reviewed_sports if s in REVIEWER_ROLES}
        names = names or {}
        return [names.get(key, role.label) for key, role in ROLES.items() if key in keys]


_NOBODY = StaffSnapshot()
_EVERYTHING = StaffSnapshot(everything=True)


def is_below_committee(snapshot: StaffSnapshot) -> bool:
    """Neither host nor admin here (``everything``) nor on a committee: the low-role view."""
    return not snapshot.everything and not (snapshot.held_keys & _COMMITTEE_KEYS)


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
    person = {f"person__{key}": value for key, value in where.items()}
    rows = held_permissions(person__user=user, **person).values_list(
        "role__permission", "limited", "leagues"
    )
    grants: set[str] = set()
    league_grants: set[tuple[int, str]] = set()
    for key, limited, league_id in rows:
        if not limited:
            grants.add(key)
        elif league_id is not None:
            league_grants.add((league_id, key))
    return StaffSnapshot(
        grants=frozenset(grants),
        league_grants=frozenset(league_grants),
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


def is_linked_referee(user, slug: str) -> bool:
    """Whether ``user`` is linked to a Referee of the tournament ``slug``.

    Remembered on the user object, so the view and the nav context processor share one query.
    """
    from soccer.models import Referee

    cache = user.__dict__.setdefault("_linked_referee", {})
    if slug not in cache:
        cache[slug] = Referee.objects.filter(
            tournament__slug=slug, person__user=user, person__status=Person.Status.APPROVED
        ).exists()
    return cache[slug]

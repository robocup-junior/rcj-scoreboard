import datetime
import io

import factory
from django.utils import timezone

from core.regions import RCJ_REGIONS


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.User"  # string form resolves lazily, after Django setup

    email = factory.Sequence(lambda n: f"user{n}@example.test")


class RegionAdminFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.RegionAdmin"

    user = factory.SubFactory(UserFactory)
    # Never "global", the default tournament region, so a bare grant is a foreign one.
    region = factory.Iterator([region.slug for region in RCJ_REGIONS[1:]])


class TournamentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Tournament"

    name = factory.Sequence(lambda n: f"Tournament {n}")
    slug = factory.Sequence(lambda n: f"tournament-{n}")
    region = "global"
    start_date = factory.LazyFunction(lambda: datetime.date.today() + datetime.timedelta(days=30))
    end_date = factory.LazyAttribute(lambda o: o.start_date + datetime.timedelta(days=2))
    timezone = "Europe/London"


class TournamentMembershipFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.TournamentMembership"

    user = factory.SubFactory(UserFactory)
    tournament = factory.SubFactory(TournamentFactory)
    role = "host"


class OrganizerRequestFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.OrganizerRequest"

    requester = factory.SubFactory(UserFactory)
    region = "global"
    name = factory.Sequence(lambda n: f"Requested Cup {n}")
    slug = factory.Sequence(lambda n: f"requested-cup-{n}")
    start_date = factory.LazyFunction(lambda: datetime.date.today() + datetime.timedelta(days=60))
    end_date = factory.LazyAttribute(lambda o: o.start_date + datetime.timedelta(days=1))
    timezone = "Europe/Berlin"


# Where the numbers of factory-made rows start that are unique under a parent (a league's order
# in its tournament, a stage's order in its league, a match's sequence in its stage): above every
# number a test or the site's own code gives one, so a test may set ``order=1`` beside a
# factory-made row.
FACTORY_NUMBER_START = 1_000_000


def free_number(siblings, field, n):
    """The factory's ``n``-th number for ``field``, or the next one free among ``siblings`` (the
    parent's rows of the same kind, or None while the parent is not saved)."""
    number = FACTORY_NUMBER_START + n
    if siblings is None:
        return number
    taken = set(siblings.filter(**{f"{field}__gte": number}).values_list(field, flat=True))
    while number in taken:
        number += 1
    return number


def _saved(parent, siblings):
    return getattr(parent, siblings) if parent.pk else None


class LeagueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.League"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"League {n}")
    abbrev = factory.Sequence(lambda n: f"L{n:03d}")
    league_type = "soccer"
    points_win = 3
    points_draw = 1
    points_loss = 0
    # The counter runs over all tournaments of a test session, so a low start would meet a
    # test's own ``order=1`` in whichever test the counter happens to pass that number.
    order = factory.LazyAttributeSequence(
        lambda o, n: free_number(_saved(o.tournament, "leagues"), "order", n)
    )


class StageFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Stage"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Stage {n}")
    order = factory.LazyAttributeSequence(
        lambda o, n: free_number(_saved(o.league, "stages"), "order", n)
    )
    league_app = "soccer"
    stage_type = "round_robin"


class TeamFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Team"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Team {n}")


class FieldFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Field"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Field {n:02d}")
    short_name = factory.LazyAttribute(lambda o: o.name.replace("Field ", "F"))


class StageEntryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.StageEntry"

    stage = factory.SubFactory(StageFactory)
    team = factory.LazyAttribute(lambda o: TeamFactory(league=o.stage.league))


class StageRoundFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.StageRound"

    stage = factory.SubFactory(StageFactory)
    index = factory.Sequence(lambda n: n + 1)
    paired_at = factory.LazyFunction(timezone.now)


class RoleFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Role"

    tournament = factory.SubFactory(TournamentFactory)
    league = None
    sport = factory.LazyAttribute(lambda o: o.league.league_type if o.league else "")
    name = factory.Sequence(lambda n: f"Role {n}")
    position = factory.Sequence(lambda n: n)


def past_entry(name="RoboCup City", year=2019, role="volunteer"):
    """An entry of ``Person.past_tournaments``."""
    return {"name": name, "year": year, "role": role}


class PastTournamentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.PastTournament"

    name = factory.Sequence(lambda n: f"RoboCup City {n}")
    year = 2019


class PersonFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Person"
        skip_postgeneration_save = True  # ``staff_roles`` saves what it changes

    tournament = factory.SubFactory(TournamentFactory)
    first_name = factory.Sequence(lambda n: f"Vol{n}")
    last_name = factory.Sequence(lambda n: f"Unteer{n}")
    email = factory.Sequence(lambda n: f"volunteer{n}@example.test")
    gender = "female"
    age = 27
    country = "SK"
    english_proficiency = "fluent"

    @factory.post_generation
    def staff_roles(self, create, roles, **kwargs):
        """``staff_roles=["rescue.judge"]``: link a login account (``user``, else one on the
        volunteer's email) and assign the roles carrying those permissions here (a reviewer
        role also gets its reviewer rows, as the app does)."""
        if not create or not roles:
            return
        from core.people.models import RoleAssignment
        from core.people.service import permission_role
        from documents.models import sync_reviewer_rows

        if self.user_id is None:
            self.user = UserFactory(email=self.email)
            self.save(update_fields=["user"])
        for key in roles:
            role = permission_role(self.tournament, key)
            RoleAssignment.objects.create(person=self, role=role)
            sync_reviewer_rows(self, role)


def loc_member(tournament, region="australia"):
    """An accepted volunteer of ``tournament`` on its LOC, which decides for ``region``."""
    from core.people.approval_models import ApprovalGroup, ApprovalGroupMember

    user = UserFactory()
    PersonFactory(tournament=tournament, user=user, email=user.email, status="approved")
    group, _ = ApprovalGroup.objects.get_or_create(
        tournament=tournament, name=f"LOC {region}", defaults={"region": region}
    )
    ApprovalGroupMember.objects.create(group=group, user=user)
    return user


def junior_exec(tournament):
    """An accepted volunteer among the junior execs of ``tournament``."""
    from core.people.approval_models import ApprovalGroup

    user = UserFactory()
    PersonFactory(tournament=tournament, user=user, email=user.email, status="approved")
    group, _ = ApprovalGroup.objects.get_or_create(
        tournament=tournament, name="Junior execs", kind=ApprovalGroup.Kind.JUNIOR_EXECS
    )
    group.members.create(user=user)
    return user


def make_applicant(*, leagues=(), referee=True, **fields):
    """A waiting volunteer application: ``PersonFactory(status="applied")`` with an account (its
    e-mail), offering to referee ``leagues`` (``Referee`` wishes in that order; one without a
    league when none) unless ``referee=False``. A decided one (another ``status``) was decided
    when it was sent unless ``decided_at`` says otherwise."""
    user = fields.pop("user", None) or UserFactory()
    fields = {
        "user": user,
        "email": user.email,
        "first_name": "Ada",
        "status": "applied",
        "applied_at": timezone.now(),
        **fields,
    }
    if fields["status"] != "applied":
        fields.setdefault("decided_at", fields["applied_at"])
    person = PersonFactory(**fields)
    person.set_referee_wishes(leagues, offer=referee)
    person.save(update_fields=["preferred_roles"])
    return person


class RoleAssignmentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.RoleAssignment"

    person = factory.SubFactory(PersonFactory)
    role = factory.LazyAttribute(lambda o: RoleFactory(tournament=o.person.tournament))


class MailTemplateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.MailTemplate"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Template {n}")
    subject = "Hello ${team_name}"
    html_body = '<p>Hi ${team_name}, visit <a href="${portal_url}">your portal</a></p>'
    is_system = False


class OutboundEmailFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.OutboundEmail"

    tournament = factory.SubFactory(TournamentFactory)
    team = factory.SubFactory(TeamFactory)
    tracking_token = factory.Sequence(lambda n: f"test-token-{n}")
    to_email = factory.Sequence(lambda n: f"mentor{n}@example.test")
    subject = "Test subject"
    html_body = "<p>Test body</p>"
    plain_body = "Test body"
    status = "queued"


class ShortLinkFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.ShortLink"

    name = factory.Sequence(lambda n: f"Short link {n}")
    code = factory.Sequence(lambda n: f"code-{n}")
    target_url = "https://example.test/target"
    created_by = factory.SubFactory(UserFactory)


def volunteer_csv(*rows: dict, header: str | None = None) -> io.BytesIO:
    """An uploaded volunteer CSV. Rows are dicts of column -> cell; unlisted cells are empty."""
    from core.people.csv_import import COLUMN_ORDER

    header = header or ",".join(COLUMN_ORDER)
    columns = header.split(",")
    lines = [header]
    for row in rows:
        lines.append(",".join(f'"{row.get(column, "")}"' for column in columns))
    upload = io.BytesIO(("\n".join(lines) + "\n").encode("utf-8"))
    upload.name = "volunteers.csv"
    return upload


def make_event_block(**kwargs):
    """A venue-level calendar event (the old event block): ``date`` plus wall-clock
    ``starts_at`` / ``ends_at`` times in the tournament's zone, ``kind``, ``grid_after``,
    ``custom_start`` (a time), ``public``; ``league=`` / ``leagues=`` name the leagues it is
    limited to (none: every league)."""
    import datetime
    import zoneinfo

    from core.models import TeamEvent

    leagues = list(kwargs.pop("leagues", ()))
    if kwargs.get("league") is not None:
        leagues.append(kwargs.pop("league"))
    else:
        kwargs.pop("league", None)
    tournament = kwargs.pop("tournament")
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    day = kwargs.pop("date")

    def at(time):
        return datetime.datetime.combine(day, time, tzinfo=tz)

    custom = kwargs.pop("custom_start", None)
    public = kwargs.pop("public", True)
    kind = kwargs.pop("kind", "blocked")
    kwargs.setdefault("grid_after", "restart" if kind == "blocked" else "")
    event = TeamEvent.objects.create(
        tournament=tournament,
        kind=kind,
        starts_at=at(kwargs.pop("starts_at")),
        ends_at=at(kwargs.pop("ends_at")),
        custom_start=at(custom) if custom else None,
        published_at=timezone.now() if public and kind != "soft" else None,
        public=bool(public and kind != "soft"),
        **kwargs,
    )
    if leagues:
        event.leagues.set(leagues)
    return event


def add_member(tournament, role):
    """A new user with a TournamentMembership of ``role``."""
    user = UserFactory()
    TournamentMembershipFactory(user=user, tournament=tournament, role=role)
    return user


def add_staff(tournament, role):
    """A new user given the permission set ``role``."""
    from tests.helpers import give_permission

    user = UserFactory()
    give_permission(user, tournament, role)
    return user


def make_rescue_league(tournament, **overrides):
    return LeagueFactory(
        **{"tournament": tournament, "league_type": "rescue", "abbrev": "RSC"} | overrides
    )

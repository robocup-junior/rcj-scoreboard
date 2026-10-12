import datetime

import factory


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.User"  # string form resolves lazily, after Django setup

    email = factory.Sequence(lambda n: f"user{n}@example.test")


class RegionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Region"

    name = factory.Sequence(lambda n: f"Region {n}")
    slug = factory.Sequence(lambda n: f"region-{n}")


class RegionAdminFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.RegionAdmin"

    user = factory.SubFactory(UserFactory)
    region = factory.SubFactory(RegionFactory)


class TournamentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Tournament"

    name = factory.Sequence(lambda n: f"Tournament {n}")
    slug = factory.Sequence(lambda n: f"tournament-{n}")
    region = factory.SubFactory(RegionFactory)
    start_date = factory.LazyFunction(lambda: datetime.date.today() + datetime.timedelta(days=30))
    end_date = factory.LazyAttribute(lambda o: o.start_date + datetime.timedelta(days=2))
    timezone = "Europe/London"


class TournamentMembershipFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.TournamentMembership"

    user = factory.SubFactory(UserFactory)
    tournament = factory.SubFactory(TournamentFactory)
    role = "host"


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
    order = factory.Sequence(lambda n: n)


class StageFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Stage"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Stage {n}")
    order = factory.Sequence(lambda n: n)
    league_app = "soccer"
    stage_type = "round_robin"


class TeamFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Team"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Team {n}")
    country = "SK"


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


class VolunteerRoleFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.VolunteerRole"

    tournament = factory.SubFactory(TournamentFactory)
    league = None
    name = factory.Sequence(lambda n: f"Role {n}")
    position = factory.Sequence(lambda n: n)


class VolunteerEventFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.VolunteerEvent"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"RoboCup City {n}")
    year = 2019


class VolunteerFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Volunteer"

    tournament = factory.SubFactory(TournamentFactory)
    first_name = factory.Sequence(lambda n: f"Vol{n}")
    last_name = factory.Sequence(lambda n: f"Unteer{n}")
    email = factory.Sequence(lambda n: f"volunteer{n}@example.test")
    gender = "female"
    age = 27
    country = "SK"
    english_proficiency = "fluent"


class VolunteerLeaguePreferenceFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.VolunteerLeaguePreference"

    volunteer = factory.SubFactory(VolunteerFactory)
    league = factory.LazyAttribute(lambda o: LeagueFactory(tournament=o.volunteer.tournament))
    rank = 1


class VolunteerRolePreferenceFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.VolunteerRolePreference"

    volunteer = factory.SubFactory(VolunteerFactory)
    role = factory.LazyAttribute(lambda o: VolunteerRoleFactory(tournament=o.volunteer.tournament))


class VolunteerAssignmentFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.VolunteerAssignment"

    volunteer = factory.SubFactory(VolunteerFactory)
    role = factory.LazyAttribute(lambda o: VolunteerRoleFactory(tournament=o.volunteer.tournament))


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

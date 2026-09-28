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


class VenueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Venue"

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

"""factory-boy factories for core models."""

import datetime

import factory


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        # String form lets factory-boy resolve the model via Django's
        # app registry on first use, not at module import time — safer
        # if anything ever imports this file before Django is set up.
        model = "core.User"

    # `example.test` is reserved by RFC 6761 — guaranteed non-resolving.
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
    abbrev = factory.Sequence(lambda n: f"L{n:03d}")  # "L000", "L001", ...
    order = factory.Sequence(lambda n: n)


class StageFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Stage"

    league = factory.SubFactory(LeagueFactory)
    name = factory.Sequence(lambda n: f"Stage {n}")
    order = factory.Sequence(lambda n: n)
    league_app = "soccer"
    stage_type = "round_robin"

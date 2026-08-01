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


class VenueFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.Venue"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Field {n:02d}")
    # Derive short_name from name so a single VenueFactory() call produces
    # internally consistent labels ("Field 03" / "F03"), not numbers drawn
    # from two independent sequences.
    short_name = factory.LazyAttribute(lambda o: o.name.replace("Field ", "F"))


class StageEntryFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.StageEntry"

    stage = factory.SubFactory(StageFactory)
    # Pin team to the stage's league so factory-built entries are
    # semantically consistent. Callers can override:
    # ``StageEntryFactory(stage=s, team=t)``.
    team = factory.LazyAttribute(lambda o: TeamFactory(league=o.stage.league))


class StageRoundFactory(factory.django.DjangoModelFactory):
    """Creates a StageRound with a sequential index per stage.

    Callers that want a specific index should pass ``index=`` explicitly.
    """

    class Meta:
        model = "core.StageRound"

    stage = factory.SubFactory(StageFactory)
    index = factory.Sequence(lambda n: n + 1)


class MailTemplateFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = "core.MailTemplate"

    tournament = factory.SubFactory(TournamentFactory)
    name = factory.Sequence(lambda n: f"Template {n}")
    subject = "Hello ${team_name}"
    html_body = "<p>Hi ${team_name}, visit <a href=\"${portal_url}\">your portal</a></p>"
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

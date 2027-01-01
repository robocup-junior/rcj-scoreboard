import datetime

import factory
from django.utils import timezone

from core.tests.factories import UserFactory
from regional import leagues
from regional.models import (
    Election,
    Institution,
    InstitutionAdmin,
    Member,
    Profile,
    Region,
    Seat,
    StandInTeam,
)


class RegionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Region

    name = factory.Sequence(lambda n: f"Region {n}")
    slug = factory.Sequence(lambda n: f"region-{n}")
    countries = ["AT"]
    leagues = ["junior-soccer", "junior-rescue"]
    state = Region.State.CHECKED
    motivation = "Teams here travel far for every tournament."
    created_by = factory.SubFactory(UserFactory)


class MemberFactory(factory.django.DjangoModelFactory):
    """A person's part in a region. ``name``, ``affiliation``, ``bio`` and ``contact`` go where
    a member reads them from: the account and its one profile."""

    class Meta:
        model = Member

    region = factory.SubFactory(RegionFactory)
    user = factory.SubFactory(UserFactory)
    name = factory.Sequence(lambda n: f"Person {n}")
    affiliation = "A school"
    bio = ""
    contact = ""

    @classmethod
    def _create(cls, model_class, *args, name, affiliation, bio, contact, **kwargs):
        user = kwargs["user"]
        user.first_name, _, user.last_name = name.partition(" ")
        user.save(update_fields=["first_name", "last_name"])
        Profile.objects.update_or_create(
            user=user, defaults={"affiliation": affiliation, "bio": bio, "contact": contact}
        )
        return super()._create(model_class, *args, **kwargs)


class InstitutionFactory(factory.django.DjangoModelFactory):
    """Confirmed, with a signed letter of intent and one admin (``admin``) unless told
    otherwise; ``admin=None`` makes it unclaimed."""

    class Meta:
        model = Institution

    region = factory.SubFactory(RegionFactory)
    name = factory.Sequence(lambda n: f"School {n}")
    country = "AT"
    admin = factory.SubFactory(UserFactory)
    confirmed_at = factory.LazyFunction(timezone.now)
    letter_leagues = ["junior-soccer"]
    letter_resources = "A room and two mentors."
    letter_roadmap = "A regional tournament every spring."
    letter_signed_at = factory.LazyFunction(timezone.now)
    letter_signed_name = "Head of school"

    @classmethod
    def _create(cls, model_class, *args, admin, **kwargs):
        institution = super()._create(model_class, *args, **kwargs)
        if admin is not None:
            InstitutionAdmin.objects.create(
                institution=institution, user=admin, state=InstitutionAdmin.State.YES
            )
        return institution


class StandInTeamFactory(factory.django.DjangoModelFactory):
    """Confirmed by its institution unless told otherwise."""

    class Meta:
        model = StandInTeam

    institution = factory.SubFactory(InstitutionFactory)
    region = factory.SelfAttribute("institution.region")
    name = factory.Sequence(lambda n: f"Team {n}")
    league = "junior-soccer"
    mentor = factory.SubFactory(UserFactory)
    confirmed_at = factory.LazyFunction(timezone.now)


class SeatFactory(factory.django.DjangoModelFactory):
    """A Junior board seat that started a month ago and runs for a year."""

    class Meta:
        model = Seat

    member = factory.SubFactory(MemberFactory)
    region = factory.SelfAttribute("member.region")
    role = Seat.Role.MEMBER
    branch = leagues.JUNIOR
    starts_on = factory.LazyFunction(lambda: timezone.localdate() - datetime.timedelta(days=30))
    ends_on = factory.LazyFunction(lambda: timezone.localdate() + datetime.timedelta(days=335))
    by_hand = True


class ElectionFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = Election

    region = factory.SubFactory(RegionFactory)
    kind = Election.Kind.LEAGUE_REP
    branch = leagues.JUNIOR
    league = "junior-soccer"
    title = "Junior Soccer representative"
    created_by = factory.SelfAttribute("region.created_by")

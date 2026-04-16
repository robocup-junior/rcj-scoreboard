"""factory-boy factories for core models."""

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

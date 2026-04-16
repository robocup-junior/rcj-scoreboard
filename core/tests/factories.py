"""factory-boy factories for core models."""

import factory


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        # String form lets factory-boy resolve the model via Django's
        # app registry on first use, not at module import time — safer
        # if anything ever imports this file before Django is set up.
        model = "core.User"

    username = factory.Sequence(lambda n: f"user{n}")
    # `example.test` is reserved by RFC 6761 — guaranteed non-resolving.
    email = factory.LazyAttribute(lambda o: f"{o.username}@example.test")

"""factory-boy factories for core models."""

import factory
from django.contrib.auth import get_user_model


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()

    username = factory.Sequence(lambda n: f"user{n}")
    # `example.test` is reserved by RFC 6761 — guaranteed non-resolving.
    email = factory.LazyAttribute(lambda o: f"{o.username}@example.test")

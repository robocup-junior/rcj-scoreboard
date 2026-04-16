"""factory-boy factories for core models.

Deliberately minimal: only the fields fixtures/tests actually consume
today. Password handling + StaffUserFactory / SuperuserFactory variants
arrive with the first test that needs them (login flow, admin-only
views, etc.). Ditto `django_get_or_create` — the Sequence below keeps
usernames unique without it.
"""

import factory
from django.contrib.auth import get_user_model


class UserFactory(factory.django.DjangoModelFactory):
    class Meta:
        model = get_user_model()

    username = factory.Sequence(lambda n: f"user{n}")
    # RFC 6761: `example.test` is reserved and guaranteed not to resolve,
    # so a factory-generated address can never accidentally reach a real
    # mailbox even if a misconfigured test actually sends mail.
    email = factory.LazyAttribute(lambda o: f"{o.username}@example.test")

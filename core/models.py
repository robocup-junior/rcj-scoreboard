from django.contrib.auth.models import AbstractUser


class User(AbstractUser):
    """Stub reserving AUTH_USER_MODEL = 'core.User' from day one.

    Zero behavior change versus auth.User. Issue #3 ALTERs this model
    to make email unique + required, set USERNAME_FIELD, blank username,
    and add external_ref = JSONField(default=dict).
    """

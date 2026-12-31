"""Accounts: the user model, its manager and region admins."""

from typing import ClassVar

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.db import models
from django.db.models.functions import Lower

from core.regions import region_choices


@models.EmailField.register_lookup
class SameEmail(models.Lookup):
    """``email__iexact`` that ignores case and nothing else."""

    lookup_name = "iexact"

    def get_prep_lookup(self):
        value = super().get_prep_lookup()
        return value.lower() if isinstance(value, str) else value

    def as_sql(self, compiler, connection):
        lhs, lhs_params = self.process_lhs(compiler, connection)
        rhs, rhs_params = self.process_rhs(compiler, connection)
        if not self.rhs_is_direct_value():
            rhs = f"LOWER({rhs})"
        return f"LOWER({lhs}) = {rhs}", (*lhs_params, *rhs_params)


class UserManager(BaseUserManager):
    @classmethod
    def normalize_email(cls, email):
        # Lowercase the whole address, not just the domain as Django does.
        return super().normalize_email(email).lower()

    def _create_user_object(self, email, password, **extra_fields):
        if not email:
            raise ValueError("email is required")
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.password = make_password(password)
        return user

    def _create_user(self, email, password, **extra_fields):
        user = self._create_user_object(email, password, **extra_fields)
        user.save(using=self._db)
        return user

    async def _acreate_user(self, email, password, **extra_fields):
        user = self._create_user_object(email, password, **extra_fields)
        await user.asave(using=self._db)
        return user

    @staticmethod
    def _with_flags(extra_fields, *, superuser):
        extra_fields.setdefault("is_staff", superuser)
        extra_fields.setdefault("is_superuser", superuser)
        if superuser:
            for flag in ("is_staff", "is_superuser"):
                if extra_fields[flag] is not True:
                    raise ValueError(f"Superuser must have {flag}=True.")
        return extra_fields

    def create_user(self, email=None, password=None, **extra_fields):
        return self._create_user(email, password, **self._with_flags(extra_fields, superuser=False))

    async def acreate_user(self, email=None, password=None, **extra_fields):
        fields = self._with_flags(extra_fields, superuser=False)
        return await self._acreate_user(email, password, **fields)

    def create_superuser(self, email=None, password=None, **extra_fields):
        return self._create_user(email, password, **self._with_flags(extra_fields, superuser=True))

    async def acreate_superuser(self, email=None, password=None, **extra_fields):
        fields = self._with_flags(extra_fields, superuser=True)
        return await self._acreate_user(email, password, **fields)

    def get_by_natural_key(self, email):
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": email})

    async def aget_by_natural_key(self, email):
        return await self.aget(**{f"{self.model.USERNAME_FIELD}__iexact": email})


class User(AbstractUser):
    email = models.EmailField(unique=True, blank=False)
    username = models.CharField(max_length=150, blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)
    # Sport keys (League.Type values) in the order this user dragged the sidebar's sport
    # groups into; see core.sports.ordered_sports. Sports missing here keep their default slot.
    nav_sport_order = models.JSONField(default=list, blank=True)

    # The language chosen in the language menu; empty until they choose one (core/i18n/choice.py).
    # db_default: the previous release can still add accounts while a deploy runs.
    language = models.CharField(max_length=20, blank=True, default="", db_default="")

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = UserManager()

    class Meta(AbstractUser.Meta):
        constraints = [models.UniqueConstraint(Lower("email"), name="core_user_email_ci_uniq")]

    def save(self, *args, **kwargs):
        if self.email:
            self.email = UserManager.normalize_email(self.email)
        # The admin JSONField form turns a cleared textarea into None on a NOT NULL column.
        if self.external_ref is None:
            self.external_ref = {}
        super().save(*args, **kwargs)


class RegionAdmin(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="region_admin_roles")
    region = models.CharField(max_length=50, choices=region_choices)
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "region"], name="core_regionadmin_user_region_uniq"
            )
        ]

    def __str__(self):
        return f"{self.user} — {self.get_region_display()}"

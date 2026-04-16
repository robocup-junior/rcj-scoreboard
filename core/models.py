from typing import ClassVar

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.db import models
from django_countries.fields import CountryField


class UserManager(BaseUserManager):
    """Manager with email (not username) as the required identifier."""

    @staticmethod
    def _normalize_email_full(email):
        """Lowercase the entire email address, not just the domain."""
        email = BaseUserManager.normalize_email(email)
        return email.lower()

    def _create_user_object(self, email, password, **extra_fields):
        if not email:
            raise ValueError("email is required")
        email = self._normalize_email_full(email)
        user = self.model(email=email, **extra_fields)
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

    def create_user(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return self._create_user(email, password, **extra_fields)

    create_user.alters_data = True  # type: ignore[attr-defined]

    async def acreate_user(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", False)
        extra_fields.setdefault("is_superuser", False)
        return await self._acreate_user(email, password, **extra_fields)

    acreate_user.alters_data = True  # type: ignore[attr-defined]

    def create_superuser(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return self._create_user(email, password, **extra_fields)

    create_superuser.alters_data = True  # type: ignore[attr-defined]

    async def acreate_superuser(self, email=None, password=None, **extra_fields):
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser must have is_staff=True.")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser must have is_superuser=True.")

        return await self._acreate_user(email, password, **extra_fields)

    acreate_superuser.alters_data = True  # type: ignore[attr-defined]

    def get_by_natural_key(self, email):
        """Case-insensitive lookup so login works regardless of casing."""
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": email})

    async def aget_by_natural_key(self, email):
        """Async case-insensitive lookup matching get_by_natural_key."""
        return await self.aget(**{f"{self.model.USERNAME_FIELD}__iexact": email})


class User(AbstractUser):
    """Custom user with email as the login identifier.

    USERNAME_FIELD is ``email``; the inherited ``username`` column is
    kept but optional (blank=True, default="").
    ``external_ref`` is a JSON bag for future ecosystem-sync IDs.
    Email is always stored lowercased (see ``save``).
    """

    email = models.EmailField(unique=True, blank=False)
    username = models.CharField(max_length=150, blank=True, default="")
    external_ref = models.JSONField(default=dict)

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS: ClassVar[list[str]] = []

    objects = UserManager()

    def save(self, *args, **kwargs):
        if self.email:
            self.email = UserManager._normalize_email_full(self.email)
        super().save(*args, **kwargs)


class Region(models.Model):
    """Geographic bucket for tournaments. Created by site admins only."""

    name = models.CharField(max_length=200, unique=True)
    slug = models.SlugField(max_length=200, unique=True)
    country_codes = CountryField(multiple=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name


class RegionAdmin(models.Model):
    """Through-model granting a user admin rights over a region."""

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="region_admin_roles")
    region = models.ForeignKey(Region, on_delete=models.PROTECT, related_name="admins")
    granted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["user", "region"],
                name="core_regionadmin_user_region_uniq",
            ),
        ]

    def __str__(self):
        return f"{self.user} — {self.region}"

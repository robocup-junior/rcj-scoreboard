"""Accounts: the user model, its manager and region admins."""

from typing import ClassVar

from django.contrib.auth.hashers import make_password
from django.contrib.auth.models import AbstractUser
from django.contrib.auth.models import UserManager as BaseUserManager
from django.db import models
from django.db.models.functions import Lower

from core.regions import region_choices


class UserManager(BaseUserManager):
    @classmethod
    def normalize_email(cls, email):
        # Lowercase the whole address, not just the domain as Django does.
        return super().normalize_email(email).lower()

    def _create_user_object(self, username, email, password, **extra_fields):
        # Accounts have no username: Django's own version refuses an empty one.
        if not email:
            raise ValueError("email is required")
        user = self.model(email=self.normalize_email(email), **extra_fields)
        user.password = make_password(password)
        return user

    def create_user(self, email=None, password=None, **extra_fields):
        return super().create_user("", email, password, **extra_fields)

    def create_superuser(self, email=None, password=None, **extra_fields):
        return super().create_superuser("", email, password, **extra_fields)

    def get_by_natural_key(self, email):
        return self.get(**{f"{self.model.USERNAME_FIELD}__iexact": email})


class User(AbstractUser):
    email = models.EmailField(unique=True, blank=False)
    username = models.CharField(max_length=150, blank=True, default="")
    external_ref = models.JSONField(default=dict, blank=True)
    # Sport keys (League.Type values) in the order this user dragged the sidebar's sport
    # groups into; see core.sports.ordered_sports. Sports missing here keep their default slot.
    nav_sport_order = models.JSONField(default=list, blank=True)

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

"""Signing the app in and out, and switching its push notifications on and off (#746)."""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets

from django.conf import settings
from django.contrib.auth import SESSION_KEY, get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from core.app_api.models import AppDevice
from core.notifications.models import (
    CHANNEL_PUSH,
    NotificationRecipientState,
    NotifiedItemState,
)
from core.notifications.push.models import PushDelivery

#: A person's app sign-ins; the one not used for longest makes way for a new one.
MAX_DEVICES = 10
SEEN_EVERY = dt.timedelta(hours=1)
KEEP_REVOKED = dt.timedelta(days=30)
KEEP_UNUSED = dt.timedelta(days=270)
KEEP_LOG = dt.timedelta(days=90)
APP_SESSION = "refmate_app"

SIGNED_OUT = "The app was signed out on this device."
SWITCHED_OFF = "Notifications were switched off on this device."


class Revoked(Exception):
    """The device was signed out while the request ran."""


def _hash(value: str | None) -> str:
    return hashlib.sha256(value.encode()).hexdigest() if value else ""


def _drop_queued(devices, reason: str) -> None:
    PushDelivery.objects.unsent().filter(device__in=devices).update(
        status=PushDelivery.Status.DROPPED, reason=reason
    )


def revoke(devices) -> int:
    """Sign out the devices of this queryset: the app's token stops working and nothing more is
    pushed. Saved one by one, so each is in the audit log. Returns how many were signed in."""
    with transaction.atomic():
        found = list(devices.filter(revoked_at__isnull=True).select_for_update(of=("self",)))
        for device in found:
            device.revoked_at = timezone.now()
            device.push_token, device.push_key, device.push_secret = None, "", ""
            device.save(update_fields=["revoked_at", "push_token", "push_key", "push_secret"])
        _drop_queued([d.pk for d in found], SIGNED_OUT)
    return len(found)


def mark_session(session) -> None:
    """Remember that the app shows its pages in this session."""
    if not session.get(APP_SESSION):
        session[APP_SESSION] = True


def made_in(user, pk: int, session_key: str) -> bool:
    """Whether this phone of the person shows its pages in the session with this key."""
    phones = AppDevice.objects.live().filter(user=user, pk=pk)
    return phones.filter(session_hash=_hash(session_key)).exists()


def sign_out_phone(user, pk: int, current: str) -> bool:
    """Sign out one of the person's phones, with the session in which the app shows its pages.

    ``session_hash`` may name an older session, so every session of the app goes that belongs to
    no other phone of theirs. Other browsers stay signed in, and so does ``current``."""
    with transaction.atomic():
        phones = AppDevice.objects.filter(user=user)
        if not revoke(phones.filter(pk=pk)):
            return False
        own = phones.get(pk=pk).session_hash
        others = set(phones.live().values_list("session_hash", flat=True))
        gone = []
        for row in Session.objects.filter(expire_date__gt=timezone.now()).iterator():
            if row.pk == current:
                continue
            hashed = _hash(row.pk)
            if hashed != own:
                data = {} if hashed in others else row.get_decoded()
                if not data.get(APP_SESSION) or data.get(SESSION_KEY) != str(user.pk):
                    continue
            gone.append(row.pk)
        Session.objects.filter(pk__in=gone).delete()
    return True


def register(user, session_key: str, platform: str, app_version: str) -> str:
    """Add a device and return its secret, which is not kept."""
    secret = secrets.token_urlsafe(32)
    with transaction.atomic():
        # One registration of a person at a time, so the limit holds.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        live = AppDevice.objects.filter(user=user, revoked_at__isnull=True)
        keep = live.order_by("-last_seen_at", "-pk").values_list("pk", flat=True)
        revoke(live.exclude(pk__in=list(keep[: MAX_DEVICES - 1])))
        AppDevice.objects.create(
            user=user,
            platform=platform,
            app_version=app_version,
            token_hash=_hash(secret),
            session_hash=_hash(session_key),
        )
    return secret


def find(secret: str) -> AppDevice | None:
    """The signed-in device with this secret, marked as seen."""
    device = (
        AppDevice.objects.live().select_related("user").filter(token_hash=_hash(secret)).first()
    )
    now = timezone.now()
    if device is not None and device.last_seen_at < now - SEEN_EVERY:
        AppDevice.objects.filter(pk=device.pk).update(last_seen_at=now)
    return device


NO_KEYS = ("", "")


def set_push_token(device: AppDevice, token: str | None, keys: tuple[str, str] = NO_KEYS) -> None:
    """Switch push on with ``token`` and the phone's encryption ``keys``, or off with None. A
    token belongs to one device: another that has it loses it."""
    keys = keys if token else NO_KEYS
    try:
        _set_push_token(device, token, keys)
    except IntegrityError:  # two devices sent the same new token at once
        _set_push_token(device, token, keys)


def _set_push_token(device: AppDevice, token: str | None, keys: tuple[str, str]) -> None:
    with transaction.atomic():
        wanted = Q(pk=device.pk)
        if token is not None:
            wanted |= Q(push_token=token)
        rows = list(AppDevice.objects.filter(wanted).order_by("pk").select_for_update())
        own = next((d for d in rows if d.pk == device.pk), None)
        if own is None or own.revoked_at:
            raise Revoked
        if own.push_token == token:
            AppDevice.objects.filter(pk=own.pk).update(push_key=keys[0], push_secret=keys[1])
            return
        had_push = AppDevice.objects.taking_push().filter(user=own.user_id).exists()
        others = [d.pk for d in rows if d.pk != own.pk]
        AppDevice.objects.filter(pk__in=others).update(push_token=None, push_key="", push_secret="")
        _drop_queued(others, SWITCHED_OFF)
        if token is None:
            _drop_queued([own.pk], SWITCHED_OFF)
        elif not had_push:
            _start_afresh(device.user.email)
        AppDevice.objects.filter(pk=own.pk).update(
            push_token=token, push_key=keys[0], push_secret=keys[1]
        )


def _start_afresh(email: str) -> None:
    """Forget what the person was told by push before. The next pass takes their schedule as
    known, so switching push on does not bring everything that changed while it was off."""
    for model in (NotifiedItemState, NotificationRecipientState):
        model.objects.filter(email__iexact=email, channel=CHANNEL_PUSH).delete()


def forget_push_token(device_id: int, token: str) -> None:
    """The push service refused ``token`` for good. One the app sent meanwhile stays."""
    if AppDevice.objects.filter(pk=device_id, push_token=token).update(push_token=None):
        _drop_queued([device_id], SWITCHED_OFF)


def prune(now) -> None:
    """Delete what is no longer needed (docs/data-protection.md)."""
    AppDevice.objects.filter(
        Q(revoked_at__lt=now - KEEP_REVOKED) | Q(last_seen_at__lt=now - KEEP_UNUSED)
    ).delete()
    finished = PushDelivery.objects.exclude(
        status__in=[PushDelivery.Status.QUEUED, PushDelivery.Status.SENDING]
    )
    finished.filter(created_at__lt=now - KEEP_LOG).delete()


@receiver(user_logged_out, dispatch_uid="core.app_api.logged_out")
def _signed_out(sender, request, user, **kwargs):
    """Signing out ends the devices made in this session. Expiry of the session does not."""
    if key := request.session.session_key:
        revoke(AppDevice.objects.filter(session_hash=_hash(key)))


@receiver(user_logged_in, dispatch_uid="core.app_api.logged_in")
def _signed_in(sender, request, user, **kwargs):
    """Signing in again gives the browser a new session key. The same person's devices move to
    it, so a later sign-out still ends them; another person's are signed out."""
    old = _hash(request.COOKIES.get(settings.SESSION_COOKIE_NAME))
    if not old:
        return
    devices = AppDevice.objects.filter(session_hash=old, revoked_at__isnull=True)
    if not devices.exists():
        return
    revoke(devices.exclude(user=user))
    if request.session.session_key is None:
        request.session.create()
    devices.filter(user=user).update(session_hash=_hash(request.session.session_key))


@receiver(post_save, sender=settings.AUTH_USER_MODEL, dispatch_uid="core.app_api.deactivated")
def _deactivated(sender, instance, created, raw=False, **kwargs):
    if not created and not raw and not instance.is_active:
        revoke(AppDevice.objects.filter(user=instance))

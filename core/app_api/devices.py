"""Signing the app in and out, and switching its push notifications on and off (#746)."""

from __future__ import annotations

import datetime as dt
import hashlib
import secrets

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.signals import user_logged_in, user_logged_out
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.db.models.signals import post_save
from django.dispatch import receiver
from django.utils import timezone

from core.app_api.models import AppDevice
from core.mail.models import OutboundEmail
from core.notifications.models import (
    CHANNEL_PUSH,
    NotificationRecipientState,
    NotifiedItemState,
)
from core.notifications.push.result import end

#: A person's app sign-ins; the one not used for longest makes way for a new one.
MAX_DEVICES = 10
SEEN_EVERY = dt.timedelta(hours=1)
KEEP_REVOKED = dt.timedelta(days=30)
#: Long enough for a phone to work again at next year's RoboCup.
KEEP_UNUSED = dt.timedelta(days=400)
#: How long a phone without a token is shown: its page session ends after this without use.
KEEP_PAGE_ONLY = dt.timedelta(seconds=settings.SESSION_COOKIE_AGE)

NO_PHONE = "No phone of this person takes notifications any more."


class Revoked(Exception):
    """The device was signed out while the request ran."""


def _hash(value: str | None) -> str:
    return hashlib.sha256(value.encode()).hexdigest() if value else ""


def _drop_without_phone(users) -> None:
    """Messages go to all phones of a person. When none is left that takes them, those still
    waiting are not sent, also not to a phone that switches notifications on later."""
    phones = AppDevice.objects.taking_push()
    for user in users:
        if not phones.filter(user=user).exists():
            waiting = [OutboundEmail.Status.QUEUED, OutboundEmail.Status.SENDING]
            rows = OutboundEmail.objects.filter(
                channel=CHANNEL_PUSH, to_email__iexact=user.email, status__in=waiting
            )
            for row in rows:
                OutboundEmail.objects.filter(pk=row.pk, status__in=waiting).update(
                    **end(row, OutboundEmail.Status.DROPPED, NO_PHONE)
                )


def revoke(devices) -> int:
    """Sign out the devices of this queryset: the app's token stops working and nothing more is
    pushed. Saved one by one, so each is in the audit log. Returns how many were signed in."""
    with transaction.atomic():
        found = list(
            devices.filter(revoked_at__isnull=True)
            .select_related("user")
            .select_for_update(of=("self",))
        )
        for device in found:
            device.revoked_at = timezone.now()
            device.push_token, device.push_key, device.push_secret = None, "", ""
            device.save(update_fields=["revoked_at", "push_token", "push_key", "push_secret"])
        _drop_without_phone({d.user for d in found})
    return len(found)


def _open_pages() -> dict[str, str]:
    """``{hash: key}`` of every session that has not ended."""
    keys = Session.objects.filter(expire_date__gt=timezone.now()).values_list("pk", flat=True)
    return {_hash(key): key for key in keys}


def end_token(device: AppDevice) -> None:
    """The app gave its token back, as it does when notifications are switched off. While its
    page is signed in, the phone stays in the person's list."""
    if device.session_hash not in _open_pages():
        revoke(AppDevice.objects.filter(pk=device.pk))
        return
    with transaction.atomic():
        device = AppDevice.objects.select_for_update().get(pk=device.pk)
        device.token_hash = device.push_token = None
        device.push_key = device.push_secret = ""
        device.save(update_fields=["token_hash", "push_token", "push_key", "push_secret"])
        _drop_without_phone([device.user])


def listed(user):
    """The phones the person can sign out: those with a token or with a page that may be open."""
    page_only = Q(token_hash=None, last_seen_at__lt=timezone.now() - KEEP_PAGE_ONLY)
    return AppDevice.objects.live().filter(user=user).exclude(page_only)


def made_in(user, pk: int, session_key: str) -> bool:
    """Whether this phone of the person shows its pages in the session with this key."""
    phones = AppDevice.objects.live().filter(user=user, pk=pk)
    return phones.filter(session_hash=_hash(session_key)).exists()


def sign_out_phone(user, pk: int, current: str) -> int:
    """Sign out one of the person's phones, with the session in which the app shows its pages.

    When that session has ended, the phone may have signed in again as another phone in the list
    that has no token yet. Those are signed out with it. Other browsers stay signed in. Returns
    how many phones were signed out."""
    with transaction.atomic():
        phones = AppDevice.objects.filter(user=user)
        if not (count := revoke(phones.filter(pk=pk))):
            return 0
        open_pages = {h: key for h, key in _open_pages().items() if key != current}
        gone = {phones.get(pk=pk).session_hash}
        if not gone & open_pages.keys():
            page_only = phones.live().filter(token_hash=None).exclude(session_hash=_hash(current))
            gone = set(page_only.values_list("session_hash", flat=True))
            count += revoke(page_only)
        Session.objects.filter(pk__in=[open_pages[h] for h in gone & open_pages.keys()]).delete()
    return count


def _in_session(user, session_key: str) -> AppDevice | None:
    return AppDevice.objects.live().filter(user=user, session_hash=_hash(session_key)).first()


def page_seen(user, session_key: str, platform: str) -> None:
    """The app shows its page to the person: keep the phone in their list."""
    device = _in_session(user, session_key)
    if device is None:
        with transaction.atomic():
            get_user_model().objects.select_for_update().get(pk=user.pk)
            if _in_session(user, session_key) is None:
                AppDevice.objects.create(
                    user=user, platform=platform, session_hash=_hash(session_key)
                )
    else:
        _mark_seen(device)


def register(user, session_key: str, platform: str, app_version: str) -> str:
    """Give the phone with this page session a token and return it; it is not kept."""
    secret = secrets.token_urlsafe(32)
    with transaction.atomic():
        # One registration of a person at a time, so the limit holds.
        get_user_model().objects.select_for_update().get(pk=user.pk)
        device = _in_session(user, session_key)
        if device is None:
            device = AppDevice(user=user, session_hash=_hash(session_key))
        device.platform, device.app_version = platform, app_version
        device.token_hash, device.last_seen_at = _hash(secret), timezone.now()
        device.save()
        live = AppDevice.objects.live().filter(user=user, token_hash__isnull=False)
        for old in live.order_by("-last_seen_at", "-pk")[MAX_DEVICES:]:
            end_token(old)
    return secret


def _mark_seen(device: AppDevice) -> None:
    now = timezone.now()
    if device.last_seen_at < now - SEEN_EVERY:
        AppDevice.objects.filter(pk=device.pk).update(last_seen_at=now)


def find(secret: str) -> AppDevice | None:
    """The signed-in device with this secret, marked as seen."""
    device = (
        AppDevice.objects.live().select_related("user").filter(token_hash=_hash(secret)).first()
    )
    if device is not None:
        _mark_seen(device)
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
        rows = list(
            AppDevice.objects.filter(wanted)
            .select_related("user")
            .order_by("pk")
            .select_for_update(of=("self",))
        )
        own = next((d for d in rows if d.pk == device.pk), None)
        if own is None or own.revoked_at or not own.token_hash:
            raise Revoked
        if own.push_token == token:
            AppDevice.objects.filter(pk=own.pk).update(push_key=keys[0], push_secret=keys[1])
            return
        had_push = AppDevice.objects.taking_push().filter(user=own.user_id).exists()
        others = [d.pk for d in rows if d.pk != own.pk]
        AppDevice.objects.filter(pk__in=others).update(push_token=None, push_key="", push_secret="")
        if token is not None and not had_push:
            _start_afresh(device.user.email)
        AppDevice.objects.filter(pk=own.pk).update(
            push_token=token, push_key=keys[0], push_secret=keys[1]
        )
        _drop_without_phone({d.user for d in rows})


def _start_afresh(email: str) -> None:
    """Forget what the person was told by push before. The next pass takes their schedule as
    known, so switching push on does not bring everything that changed while it was off."""
    for model in (NotifiedItemState, NotificationRecipientState):
        model.objects.filter(email__iexact=email, channel=CHANNEL_PUSH).delete()


def forget_push_token(device_id: int, token: str) -> None:
    """The push service refused ``token`` for good. One the app sent meanwhile stays."""
    AppDevice.objects.filter(pk=device_id, push_token=token).update(
        push_token=None, push_key="", push_secret=""
    )


def prune(now) -> None:
    """Delete what is no longer needed (docs/data-protection.md)."""
    AppDevice.objects.filter(
        Q(revoked_at__lt=now - KEEP_REVOKED)
        | Q(last_seen_at__lt=now - KEEP_UNUSED)
        | Q(token_hash=None, last_seen_at__lt=now - KEEP_PAGE_ONLY)
    ).delete()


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

"""The endpoints of the RefMate app under ``/api/v1/app/``; shapes and status codes are a
contract with the app (#746).

``session`` and ``devices`` work with the web view's session cookie. The others take the device's
own token (``Authorization: Bearer``) and read no cookie, so they work after the session ended.
"""

from __future__ import annotations

import json
from functools import wraps

from django.http import HttpResponse, JsonResponse
from django.middleware.csrf import get_token
from django.utils import timezone
from django.utils.crypto import salted_hmac
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django_ratelimit.core import is_ratelimited

from core.app_api import devices
from core.app_api.calendar import calendar_items
from core.app_api.models import PUSH_TOKEN_MAX, AppDevice
from core.models import SiteSettings
from core.notifications.push import webpush
from core.notifications.push.config import client_config

REGISTER_RATE = "20/h"  # of one person: the app signs in a few times a day at most
_BEARER = "Bearer "


def _refused(status: int, reason: str) -> JsonResponse:
    return JsonResponse({"ok": False, "reason": reason}, status=status)


def _body(request) -> dict | None:
    try:
        body = json.loads(request.body)
    except ValueError:  # also bytes that are not UTF-8
        return None
    return body if isinstance(body, dict) else None


def device_view(view):
    """Pass the device whose token the request carries; 401 without a signed-in one."""

    @csrf_exempt
    @never_cache
    @wraps(view)
    def wrapped(request):
        header = request.headers.get("Authorization", "")
        secret = header[len(_BEARER) :].strip() if header.startswith(_BEARER) else ""
        device = devices.find(secret) if secret else None
        if device is None:
            return _refused(401, "signed_out")
        try:
            return view(request, device)
        except devices.Revoked:
            return _refused(401, "signed_out")

    return wrapped


def _user_key(user) -> str:
    """The same for a person at every sign-in, and no use for anything else."""
    return salted_hmac("core.app_api.user_key", str(user.pk), algorithm="sha256").hexdigest()[:32]


@never_cache
@require_GET
def session(request):
    signed_in = request.user.is_authenticated
    if signed_in:
        agent = request.headers.get("User-Agent", "")
        platform = AppDevice.Platform.ANDROID if "Android" in agent else AppDevice.Platform.IOS
        devices.page_seen(request.user, request.session.session_key, platform)
    return JsonResponse(
        {
            "signed_in": signed_in,
            "user_key": _user_key(request.user) if signed_in else None,
            "csrf_token": get_token(request),
            "push": client_config(SiteSettings.load()),
        }
    )


@never_cache
@require_POST
def device_list(request):
    if not request.user.is_authenticated:
        return _refused(401, "signed_out")
    body = _body(request)
    version = body.get("app_version", "") if body else ""
    if (
        body is None
        or body.get("platform") not in AppDevice.Platform.values
        or not isinstance(version, str)
        or len(version) > AppDevice._meta.get_field("app_version").max_length
        or "\0" in version
    ):
        return _refused(400, "invalid")
    if is_ratelimited(
        request,
        group="app_devices",
        key=lambda group, req: str(req.user.pk),
        rate=REGISTER_RATE,
        increment=True,
    ):
        response = _refused(429, "too_many")
        response["Retry-After"] = "3600"
        return response
    secret = devices.register(request.user, request.session.session_key, body["platform"], version)
    return JsonResponse({"device_token": secret}, status=201)


@require_http_methods(["PATCH", "DELETE"])
@device_view
def device(request, device):
    if request.method == "DELETE":
        devices.end_token(device)
        return HttpResponse(status=204)
    body = _body(request)
    if body is None or "push_token" not in body:
        return _refused(400, "invalid")
    token = body["push_token"]
    if token is not None and (
        not isinstance(token, str)
        or not 0 < len(token) <= PUSH_TOKEN_MAX
        or not token.isascii()
        or not token.isprintable()
    ):
        return _refused(400, "invalid")
    keys = body.get("encryption")
    if keys is None:
        keys = {"key": "", "secret": ""}
    elif not isinstance(keys, dict) or not webpush.valid_keys(keys.get("key"), keys.get("secret")):
        return _refused(400, "invalid")
    devices.set_push_token(device, token, (keys["key"], keys["secret"]))
    return HttpResponse(status=204)


@require_GET
@device_view
def calendar(request, device):
    return JsonResponse({"items": calendar_items(device.user, timezone.now())})

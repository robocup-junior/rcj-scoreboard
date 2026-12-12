"""The signed-in user's tournament shortcuts, in the order they were pinned."""

import json

from django.http import JsonResponse
from django.views import View

from core.mixins import LoginRequiredVisibleMixin
from core.models import UserPreference
from core.web.saved_filters import PINS, preferences


class SidebarPinView(LoginRequiredVisibleMixin, View):
    http_method_names = ["post"]

    def post(self, request, **kwargs):
        try:
            data = json.loads(request.body)
        except ValueError:
            return JsonResponse({"error": "Expected a pin and its state."}, status=400)
        key = data.get("key") if isinstance(data, dict) else None
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 512
            or not isinstance(data.get("pinned"), bool)
        ):
            return JsonResponse({"error": "Invalid shortcut."}, status=400)

        # Keys are opaque. The browser only offers destinations from the current sidebar.
        pins = preferences(request, self.tournament.slug).get(PINS, [])
        identity = {"user": request.user, "tournament": self.tournament, "key": PINS}
        if data["pinned"] and key not in pins:
            pins.append(key)
        elif not data["pinned"] and key in pins:
            pins.remove(key)
        if pins:
            UserPreference.objects.update_or_create(**identity, defaults={"value": pins})
        else:
            UserPreference.objects.filter(**identity).delete()
        return JsonResponse({"ok": True, "pins": pins})

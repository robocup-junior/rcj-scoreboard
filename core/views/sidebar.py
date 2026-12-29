"""The signed-in user's tournament shortcuts, in the order they were pinned."""

import json

from django.db import transaction
from django.http import JsonResponse
from django.utils.translation import gettext as _
from django.views import View

from core.mixins import LoginRequiredVisibleMixin
from core.models import UserPreference
from core.web.saved_filters import PINS


class SidebarPinView(LoginRequiredVisibleMixin, View):
    http_method_names = ["post"]

    def post(self, request, **kwargs):
        try:
            data = json.loads(request.body)
        except ValueError:
            return JsonResponse({"error": _("Expected a pin and its state.")}, status=400)
        key = data.get("key") if isinstance(data, dict) else None
        if (
            not isinstance(key, str)
            or not 1 <= len(key) <= 512
            or not isinstance(data.get("pinned"), bool)
        ):
            return JsonResponse({"error": _("Invalid shortcut.")}, status=400)

        # Keys are opaque. The browser only offers destinations from the current sidebar.
        with transaction.atomic():
            # Lock before reading. For concurrent first pins the unique key serializes inserts.
            preference, _created = UserPreference.objects.select_for_update().get_or_create(
                user=request.user, tournament=self.tournament, key=PINS, defaults={"value": list}
            )
            pins = preference.value
            if data["pinned"] and key not in pins:
                pins.append(key)
            elif not data["pinned"] and key in pins:
                pins.remove(key)
            if pins:
                preference.save(update_fields=["value", "updated_at"])
            else:
                preference.delete()
        return JsonResponse({"ok": True, "pins": pins})

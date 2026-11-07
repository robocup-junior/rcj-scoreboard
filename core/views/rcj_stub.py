"""A stub command view that answers the four shapes of FRONTEND-ARCHITECTURE 1.3.

It is not routed in the app. ``core/tests/test_rcj_contract.py`` mounts it in a test urlconf and
posts to it, so ``static/js/rcj.js`` and the server side of every command agree on one contract:

* 200 ``{ok, message, state}``
* 409 ``{needs_confirm, warnings, token}`` (until the request carries ``confirm``)
* 409 ``{stale, message, state}``
* 400/403 ``{error, errors}`` and 423 ``{ok: false, reason: "archived"}``

The request's ``mode`` picks the answer, so a test (or a person with curl) can ask for each one.
"""

import json

from django.http import JsonResponse
from django.views import View


class RcjStubCommandView(View):
    http_method_names = ["post"]

    def post(self, request):
        try:
            body = json.loads(request.body or b"{}")
        except ValueError:
            body = None
        if not isinstance(body, dict):
            return self._answer(
                {"error": "Send a JSON object.", "errors": ["Send a JSON object."]}, 400
            )
        mode = body.get("mode", "ok")
        if mode == "confirm" and not body.get("confirm"):
            warnings = [
                {"kind": "overlap", "level": "amber", "text": "It overlaps Lunch."},
                {"kind": "table-closed", "level": "red", "text": "The table is closed then."},
            ]
            return self._answer(
                {
                    "needs_confirm": True,
                    "warnings": warnings,
                    "token": "t1",
                    "kinds": ["overlap", "table-closed"],
                },
                409,
            )
        if mode == "stale" or (body.get("token") not in (None, "current")):
            return self._answer(
                {
                    "stale": True,
                    "message": "Poster was changed by Anna 2 minutes ago. Nothing was saved.",
                    "state": {"token": "current"},
                },
                409,
            )
        if mode == "error":
            return self._answer(
                {
                    "error": "That table does not take the league.",
                    "errors": ["That table does not take the league."],
                },
                400,
            )
        if mode == "forbidden":
            return self._answer({"error": "You may not do that."}, 403)
        if mode == "archived":
            return self._answer({"ok": False, "reason": "archived"}, 423)
        return self._answer(
            {
                "ok": True,
                "message": "Done.",
                "state": {"token": "current", "echo": body.get("value")},
            },
            200,
        )

    @staticmethod
    def _answer(payload, status):
        response = JsonResponse(payload, status=status)
        response["Cache-Control"] = "no-store"
        return response

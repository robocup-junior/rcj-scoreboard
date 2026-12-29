"""The Ctrl K overlay's data (``core.web.jump_search``) and the results grid's number lookup."""

import json

from django.contrib import messages
from django.contrib.auth.mixins import LoginRequiredMixin
from django.http import HttpResponse, JsonResponse
from django.shortcuts import redirect
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_variables
from django.views.generic import View

from core.i18n import choice
from core.mixins import LoginRequiredVisibleMixin, RoleRequiredMixin
from core.roles import Cap, Sport
from core.web import jump_search
from core.web.nav import safe_next_url
from soccer.match_numbers import find_match


def _private_json(data):
    response = JsonResponse(data)
    # Names of people, many of them minors: nothing keeps a copy.
    response["Cache-Control"] = "no-store"
    return response


def _page_language(request):
    """An English page asks with ``?english=1``: its overlay answers like it."""
    if request.GET.get("english"):
        choice.keep_english(request)


def _body(request) -> dict:
    try:
        data = json.loads(request.body)
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


class JumpStateView(LoginRequiredMixin, View):
    """GET: what the overlay lists before the user types (``?t=`` the tournament the page is
    in). POST: a place the user went to, for the account's recent places."""

    def get(self, request):
        _page_language(request)
        state = jump_search.open_state(
            request, request.GET.get("t"), with_sidebar=bool(request.GET.get("nav"))
        )
        return _private_json(state)

    def post(self, request):
        jump_search.record(request, _body(request))
        return HttpResponse(status=204)


class JumpSearchView(LoginRequiredVisibleMixin, View):
    """Matches, runs, teams and people of the tournament. A POST, so the typed text (a name)
    stays out of access logs; it writes nothing."""

    allow_when_archived = True

    # Keeps the name out of an error report's local variables, here and in every call below.
    @method_decorator(sensitive_variables())
    def post(self, request, **kwargs):
        _page_language(request)
        q = _body(request).get("q")
        # Postgres refuses NUL in text.
        q = q.replace("\x00", "").strip() if isinstance(q, str) else ""
        items = jump_search.search(request, self.tournament, q) if 0 < len(q) <= 100 else []
        return _private_json({"results": items})


class JumpView(RoleRequiredMixin, View):
    """The results grid's "Enter result for match #" (and old links to it): soccer only."""

    allow_when_archived = True  # Lookup and redirect only.

    def has_required_role(self, user, tournament):
        return Cap.RESULTS_ENTER in self.staff.caps(sport=Sport.SOCCER)

    def get(self, request, *args, **kwargs):
        return self._jump(request, request.GET)

    def post(self, request, *args, **kwargs):
        return self._jump(request, request.POST)

    def _jump(self, request, params):
        ref = (params.get("number") or params.get("code") or "").strip()
        match = find_match(self.tournament, ref) if ref else None
        if match and match.number is not None:
            return redirect(self.url("soccer:match_edit", number=match.number))
        if ref:
            messages.error(request, f"There is no match {ref} in this tournament.")
        else:
            messages.error(request, "Enter a match number.")
        return redirect(safe_next_url(request) or self.url("soccer:results_entry"))

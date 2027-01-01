"""A voter's own key for one election: the page to manage it, and what that page saves.

The key itself is made and kept in the voter's browser. This side only ever holds the public
half (on the roll) and, if the voter asks for it, a copy locked with a passphrase that never
leaves the browser either (``KeyCopy``).

Only a secret ballot has keys: for an open vote none of these addresses exists.
"""

import json

from django.http import Http404, JsonResponse
from django.views import View
from django.views.generic import TemplateView

from regional import access, electorate
from regional.ballot import service
from regional.models import KeyCopy
from regional.views.elections import _ElectionMixin, lateness, page_data

#: A locked copy is a short JSON text (``RcjBallot.lockKey``); anything longer is not one.
MAX_COPY_CHARS = 1000


def _refusal(refused: service.Refused) -> JsonResponse:
    return JsonResponse(
        {"ok": False, "code": refused.code, "message": refused.message, **refused.extra},
        status=refused.status,
    )


def _posted(request) -> dict:
    try:
        data = json.loads(request.body)
    except ValueError:
        raise service.Refused(
            "The request could not be read.", code="malformed", status=400
        ) from None
    if not isinstance(data, dict) or not isinstance(data.get("slot"), str):
        raise service.Refused("The request could not be read.", code="malformed", status=400)
    return data


class _SecretBallotMixin(_ElectionMixin):
    """An election voted on by secret ballot; an open vote is not found here."""

    def get_election(self):
        election = super().get_election()
        if not election.is_secret:
            raise Http404
        return election


class KeyView(_SecretBallotMixin, TemplateView):
    """Manage my own key: copy it, bring it to another browser, or have it replaced."""

    need = access.PARTICIPANT
    template_name = "regional/election_key.html"

    def get_context_data(self, **kwargs):
        election = self.get_election()
        data = page_data(election, self.request.user)
        if not data["votes"]:
            raise Http404
        return super().get_context_data(election=election, page_data=data, **kwargs)


class _KeyApiView(_SecretBallotMixin, View):
    """JSON in, JSON out, for the signed-in voter's own votes only."""

    need = access.PARTICIPANT

    def entry(self, slot_key: str):
        election = self.get_election()
        slot = service.find_slot(election, self.request.user, slot_key)
        return service.entry_of(election, slot)


class RegisterView(_KeyApiView):
    def post(self, request, *args, **kwargs):
        election = self.get_election()
        try:
            data = _posted(request)
            entry = service.enter_key(
                election,
                request.user,
                data["slot"],
                data.get("key") if isinstance(data.get("key"), str) else "",
                replace=data.get("replace") is True,
            )
        except service.Refused as refused:
            return _refusal(refused)
        return JsonResponse(
            {
                "ok": True,
                "seq": entry.seq,
                "key": entry.public_key,
                **lateness(election, entry),
            }
        )


class CopyView(_KeyApiView):
    """The passphrase-locked copy of a key: fetch it, store it, or delete it."""

    def get(self, request, *args, **kwargs):
        try:
            entry = self.entry(request.GET.get("slot", electorate.OWN_SLOT))
        except service.Refused as refused:
            return _refusal(refused)
        copy = KeyCopy.objects.filter(entry=entry).first() if entry else None
        if copy is None:
            return JsonResponse({"ok": False, "code": "no_copy"}, status=404)
        return JsonResponse({"ok": True, "locked": copy.locked})

    def post(self, request, *args, **kwargs):
        try:
            data = _posted(request)
            locked = data.get("locked") or ""
            if not isinstance(locked, str) or len(locked) > MAX_COPY_CHARS:
                raise service.Refused("That is not a locked key.", code="malformed", status=400)
            key = data.get("key") if isinstance(data.get("key"), str) else ""
            kept = service.keep_copy(self.get_election(), request.user, data["slot"], key, locked)
        except service.Refused as refused:
            return _refusal(refused)
        return JsonResponse({"ok": True, "copy": kept})

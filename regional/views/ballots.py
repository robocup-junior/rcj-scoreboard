"""The three addresses a ballot needs: the roll, the ballot box, and the ballots for checking.

They are addressed by the election's public name alone and never look at who is asking: no
session, no account, no address is read here, and nothing about the request is stored with a
ballot. The page sends a ballot without cookies (``static/js/regional_election.js``), so the
request carries nothing that names the voter either.

Until an election is closed the ballots stay in the box: the only question answered is whether
a ballot with a given tag is in it, which a voter's own key can ask and nobody else can.

An open vote has no roll and no ballot box, so it is not found at any of the three.
"""

import re

from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404
from django.views.decorators.cache import never_cache
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from regional.ballot import service
from regional.models import Election

_TAG = re.compile(r"[0-9a-f]{64}")


def _election(uid) -> Election:
    return get_object_or_404(
        Election.objects.select_related("region"), uid=uid, ballot=Election.Mode.SECRET
    )


@require_GET
@never_cache
def roll(request, uid):
    return JsonResponse(service.roll_payload(_election(uid)))


@csrf_exempt  # sent without cookies on purpose; the signature is what admits a ballot
@require_POST
@never_cache
def cast(request, uid):
    election = _election(uid)
    try:
        service.cast(election, request.body)
    except service.Refused as refused:
        return JsonResponse(
            {"ok": False, "code": refused.code, "message": refused.message, **refused.extra},
            status=refused.status,
        )
    return JsonResponse({"ok": True})


@require_GET
@never_cache
def ballots(request, uid):
    election = _election(uid)
    tag = request.GET.get("tag")
    if tag is not None:
        if not _TAG.fullmatch(tag):
            raise Http404
        return JsonResponse({"counted": service.is_counted(election, tag)})
    if not election.is_closed:
        return JsonResponse({"closed": False, "ballots": []})
    return JsonResponse({"closed": True, **service.ballots_payload(election)})

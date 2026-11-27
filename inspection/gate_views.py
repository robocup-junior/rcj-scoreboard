"""What the match and run pages share of the inspection gate: the POST that confirms conditions."""

from django.contrib import messages

from core.ids import parse_pk


def confirm_conditions_post(request, kind, obj) -> None:
    """Confirm the ticked ``condition`` ids of ``obj`` (a match, a run) and tell the user.

    Only before the occasion is played; the caller has checked who may and holds
    ``lock_tournament``, and redirects afterwards.
    """
    ids = [pk for raw in request.POST.getlist("condition") if (pk := parse_pk(raw)) is not None]
    if not kind.is_open(obj):
        messages.error(
            request, f"Conditions can only be confirmed before the {kind.noun} is played."
        )
    elif not ids:
        messages.error(request, "Tick the conditions that have been met.")
    else:
        confirmed = kind.confirm_conditions(obj, ids, user=request.user, via="web")
        noun = "condition" if confirmed == 1 else "conditions"
        messages.success(request, f"Confirmed {confirmed} {noun}.")

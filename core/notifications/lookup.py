"""“Why wasn't I notified?” for one address, answered by the planner's own dry run."""

from django.utils import timezone

from core.models import NotificationOptIn, NotificationSettings, TeamFollow, tournament_tz
from core.notifications.audience import audience, extra_scopes, referees_at
from core.notifications.message import fmt_when
from core.notifications.planner import plan_tournament


def explain(tournament, email: str, *, teams, referees: bool, everything: bool) -> dict:
    """What the page shows about ``email`` (lower case): its roles, its consent, why it gets
    nothing (``reasons``) and what the planner tracks for it (``rows``).

    The reader sees it through what they may read: ``teams`` (a queryset), the ``referees`` or
    not, or ``everything`` (a host), which adds follows, staff seats and other roles."""
    conf = NotificationSettings.objects.filter(tournament=tournament).first()
    enabled = conf is not None and conf.enabled
    contact_of = teams.filter(contacts__email__iexact=email).distinct()
    refereeing = referees_at(tournament, email) if referees else []
    follows, seats, recipient = [], set(), None
    if everything:
        follows = (
            TeamFollow.objects.filter(
                tournament=tournament,
                email__iexact=email,
                confirmed_at__isnull=False,
                unsubscribed_at__isnull=True,
            )
            .select_related("team")
            .order_by("pk")
        )
        seats = extra_scopes(tournament, email)
        recipient = audience(tournament, conf=conf).get(email)
    can_view_consent = everything or bool(contact_of) or bool(refereeing)
    optin = None
    if can_view_consent:
        optin = NotificationOptIn.objects.filter(tournament=tournament, email__iexact=email).first()
    reasons = []
    if not enabled:
        reasons.append("Notifications are switched off for this tournament.")
    if not contact_of and not refereeing and not follows and not seats:
        reasons.append(
            "This address is not a team contact, an active referee sign-in or a staff or "
            "volunteer account in this tournament (a removed contact or inactive referee "
            "stops getting messages)."
            if everything
            else "This address is not a team contact or referee in your part of the "
            "tournament. It may have another role that only a host can look up."
        )
    if follows and enabled and not conf.public_follow_enabled and recipient is None:
        reasons.append("Public team following is switched off for this tournament.")
    if can_view_consent and not follows:
        if optin is None:
            reasons.append("They have not opted in: nobody recorded their consent.")
        elif not optin.active:
            opted_out = timezone.localtime(optin.opted_out_at, tournament_tz(tournament))
            reasons.append(f"They opted out on {opted_out:%-d %b %Y %H:%M %Z}.")
    rows, held = [], ""
    if not reasons:
        readable = None if everything else set(teams.values_list("pk", flat=True))
        rows, held = _tracked(tournament, email, readable, referees)
    return {
        "teams": contact_of,
        "referees": refereeing,
        "follows": follows,
        "staff_account": any(kind == "user" for kind, _ in seats),
        "optin": optin,
        "preferences": recipient.optin if recipient else optin,
        "can_view_consent": can_view_consent,
        "reasons": reasons,
        "rows": rows,
        "held": held,
    }


def _tracked(tournament, email, teams: set[int] | None, referees: bool) -> tuple[list[dict], str]:
    """The items the planner tracks for ``email``, what it does next with each, and why pending
    changes are held. A reader with only ``teams`` (``None``: everything) sees the items of those
    teams, for the whole team or its contacts of one kind, and with ``referees`` theirs."""

    def readable(state) -> bool:
        kind, pk = (state.current_fp or state.notified_fp or {}).get("_scope") or ("", None)
        if kind == "team" or kind.startswith("team_"):
            return pk in teams
        return kind == "referee" and referees

    def shown(fp):
        start = fp and fp.get("start")
        return fp and {**fp, "start": fmt_when(start, tz) if start else ""}

    tz = tournament_tz(tournament)
    rows, held = [], ""
    for plan in plan_tournament(tournament, only_email=email, dry_run=True):
        held = plan.held
        rows += [
            {
                "title": state.title,
                "told": shown(state.notified_fp),
                "now": shown(state.current_fp),
                "pending": state.pending_since,
                "note": plan.notes.get(state.item_key, ""),
            }
            for state in plan.save
            if teams is None or readable(state)
        ]
    return rows, held

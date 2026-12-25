"""Ask each active host once on the 30th local day after the tournament."""

from datetime import timedelta

from django.urls import reverse

from core.models import OutboundEmail, TournamentMembership, tournament_tz

DELAY = timedelta(days=30)


def prompt_due(tournament, now):
    return now.astimezone(tournament_tz(tournament)).date() == tournament.end_date + DELAY


def archive_prompts(tournament, now) -> list[OutboundEmail]:
    if not prompt_due(tournament, now):
        return []
    hosts = tournament.memberships.filter(
        role=TournamentMembership.Role.HOST, user__is_active=True
    ).exclude(user__email="")
    return [
        OutboundEmail(
            tournament=tournament,
            kind=OutboundEmail.Kind.ARCHIVE_PROMPT,
            types=[OutboundEmail.Kind.ARCHIVE_PROMPT],
            to_email=email,
            subject=f"Ready to archive {tournament.name}?"[:255],
            send_after=now,
            dedupe_key=f"archive:{tournament.pk}:{user_id}",
            payload={
                "end_date": tournament.end_date.isoformat(),
                "lines": [
                    "Your tournament ended 30 days ago. If the results are final, "
                    "you can make the tournament read-only.",
                    "You can download a copy from Settings. Nothing changes until "
                    "you confirm the archive.",
                ],
                "link_path": reverse("tournament:archive", args=[tournament.slug]),
                "link_label": "Review archive options",
                "why": "you host this tournament",
            },
        )
        for user_id, email in hosts.values_list("user_id", "user__email")
    ]

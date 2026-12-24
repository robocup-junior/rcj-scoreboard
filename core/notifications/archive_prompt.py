"""Ask each active host once on the 30th local day after the tournament."""

from datetime import timedelta

from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext

from core.mail.language import reader_language
from core.models import OutboundEmail, TournamentMembership, tournament_tz

DELAY = timedelta(days=30)


def prompt_due(tournament, now):
    return now.astimezone(tournament_tz(tournament)).date() == tournament.end_date + DELAY


def _texts(tournament):
    return {
        "subject": gettext("Ready to archive %(tournament)s?") % {"tournament": tournament.name},
        "lines": [
            gettext(
                "Your tournament ended 30 days ago. If the results are final, you can make the "
                "tournament read-only."
            ),
            gettext(
                "You can download a copy from Settings. Nothing changes until you confirm the "
                "archive."
            ),
        ],
        "link_label": gettext("Review archive options"),
        "why": gettext("you host this tournament"),
    }


def preview_archive_prompts(now):
    # Local dates can be a day either side of UTC. Skip old tournaments on rollout.
    target = now.date() - DELAY
    hosts = (
        TournamentMembership.objects.filter(
            role=TournamentMembership.Role.HOST,
            user__is_active=True,
            tournament__is_archived=False,
            tournament__end_date__range=(target - timedelta(days=1), target + timedelta(days=1)),
        )
        .exclude(user__email="")
        .select_related("tournament", "user")
    )
    prompts = []
    for host in hosts:
        tournament = host.tournament
        if not prompt_due(tournament, now):
            continue
        language = reader_language(tournament, host.user)
        with translation.override(language):
            texts = _texts(tournament)
        prompts.append(
            OutboundEmail(
                tournament=tournament,
                kind=OutboundEmail.Kind.ARCHIVE_PROMPT,
                types=[OutboundEmail.Kind.ARCHIVE_PROMPT],
                to_email=host.user.email,
                subject=texts.pop("subject")[:255],
                send_after=now,
                dedupe_key=f"archive:{tournament.pk}:{host.user_id}",
                payload={
                    **texts,
                    "language": language,
                    "end_date": tournament.end_date.isoformat(),
                    "link_path": reverse("tournament:archive", args=[tournament.slug]),
                },
            )
        )
    from core.notifications.planner import _fresh_deliveries

    return _fresh_deliveries(prompts), ""


def plan_archive_prompts(now):
    prompts, _ = preview_archive_prompts(now)
    OutboundEmail.objects.bulk_create(prompts, ignore_conflicts=True)

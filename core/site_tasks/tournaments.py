"""Site tasks about tournaments and the site's questions: see core.site_tasks."""

from __future__ import annotations

import logging

from django.db import transaction
from django.template.defaultfilters import pluralize
from django.urls import reverse

from core.setup.todo_rules import SITE, TodoKind
from core.site_tasks import SiteTask

logger = logging.getLogger(__name__)

ARCHIVED = "archived_personal_data"
QUESTION = "orphan_question"

KINDS = (
    TodoKind(
        ARCHIVED,
        "Archived tournaments that still hold personal data",
        SITE,
        help="As soon as an archived tournament holds data that deleting on archiving removes.",
        site=True,
    ),
    TodoKind(
        QUESTION,
        "Questions without a tournament waiting for an answer",
        SITE,
        after_s=3600,
        lowest=60,
        highest=86400,
        unit="it was asked",
        site=True,
    ),
)


def _flagged():
    """The archived tournaments that may still hold personal data."""
    from core.models import Tournament

    return Tournament.objects.filter(is_archived=True, archived_without_deletion=True).order_by(
        "pk"
    )


def clear_emptied_archives() -> None:
    """Take the flag off the archived tournaments that hold nothing to delete any more, so the
    start page stops looking at them. Run once a day by the scheduler's pass. A tournament that
    fails is logged and left for the next day; the others are still looked at."""
    from core.archive import lock_tournament
    from core.models import Tournament
    from core.teams.contact_retention import clear_kept_flag

    for pk in _flagged().values_list("pk", flat=True):
        try:
            with transaction.atomic():
                tournament = lock_tournament(pk, refuse_archived=False)
                if tournament.is_archived:  # not unarchived meanwhile
                    clear_kept_flag(tournament)
        except Tournament.DoesNotExist:
            continue  # deleted meanwhile
        except Exception:
            logger.exception("Checking the kept data of tournament %s failed", pk)


def _archived_items() -> list[SiteTask]:
    """One item per archived tournament from which ``purge_kept_data`` would still delete
    something. Only those flagged ``archived_without_deletion`` are looked at (about nine
    queries each), and none while deleting is off."""
    from core.models import SiteSettings
    from core.teams.contact_retention import kept_data

    if not SiteSettings.deletes_data():
        return []
    items = []
    for tournament in _flagged():
        kept = kept_data(tournament)
        if not any(kept):
            continue
        items.append(
            SiteTask(
                step="archived_personal_data",
                case=str(tournament.pk),
                title=f"{tournament.name} is archived but still holds personal data.",
                action=f"Delete {kept.listing()} on its Archive page.",
                url=reverse("tournament:archive", kwargs={"slug": tournament.slug}),
                link_text="Archive page",
            )
        )
    return items


def _question_item(now, rules) -> list[SiteTask]:
    """One item for every question without a tournament that has waited longer than the limit."""
    from core.enquiries.access import awaiting_reply, with_waiting_since, without_tournament

    limit = rules.after(QUESTION)
    waiting = with_waiting_since(awaiting_reply(without_tournament())).filter(
        waiting_since__lt=now - limit
    )
    # A question that waits again (answered, then asked again) is a new case.
    cases = sorted(waiting.values_list("pk", "waiting_since"))
    if not cases:
        return []
    count = len(cases)
    minutes = int(limit.total_seconds() // 60)
    return [
        SiteTask(
            step="orphan_question",
            title=(
                f"{count} question{pluralize(count)} without a tournament"
                f" {pluralize(count, 'has,have')} waited over {minutes} minutes for an answer."
            ),
            action="Answer them or hand them to a tournament.",
            url=reverse("core:question_list"),
            link_text="Questions",
            covers=tuple(f"{QUESTION}:{pk}:{since.isoformat()}" for pk, since in cases),
        )
    ]


def tasks(now, rules) -> list[SiteTask]:
    items = []
    if rules.on(ARCHIVED):
        items.extend(_archived_items())
    if rules.on(QUESTION):
        items.extend(_question_item(now, rules))
    return items

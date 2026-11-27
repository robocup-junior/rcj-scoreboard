"""The publish to-do of a stage (P-P2): "Publish 3 changes in SE · Swiss".

One function that ``soccer.todo`` calls where the stage's items are built (lane S2 owns that
file; this one is ours). It opens the calendar filtered to the stage, where Publish lives.
Draft events have no stage; they are in the publish bar (``core.publish.bar``) and, once P-C19
is forward, in a tournament-wide to-do built from ``core.publish.items``.
"""

from __future__ import annotations

from urllib.parse import urlencode

from django.urls import reverse

from core.roles import Cap


def publish_changes_item(add, ctx, league, stage, summary, *, kw, due) -> None:
    changed = summary.changed_count if summary else 0
    if not changed:
        return
    url = reverse("tournament:calendar", kwargs={"slug": ctx.tournament.slug})
    add(
        "publish_changes",
        3,
        title=(
            f"Publish {changed} change{'s' if changed != 1 else ''} in "
            f"{league.abbrev} · {stage.name}"
        ),
        hint=(
            f"Teams and the public still see the published values in {stage.name}; "
            "nobody is notified until you publish the changes."
        ),
        url=url + "?" + urlencode({"stage": stage.pk}),
        cap=Cap.SCHEDULE_EDIT,
        required=False,
        due=due,
        done=False,
        ready=True,
    )

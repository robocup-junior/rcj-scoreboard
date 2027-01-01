"""The bylaws of the invented regions: Lantern Coast has adopted a version with an article of
its own and the default election rules, and has a draft that was sent for feedback. The draft
shortens a chair's term and lets a chair serve three terms in a row, which the Federation's
procedures do not allow: it shows the red warning. Marble Valley runs on the defaults."""

import datetime

from django.utils import timezone

from regional import log
from regional.bylaws import drafts, template
from regional.demo import YOU, Demo, user
from regional.models import BylawsVersion
from regional.rules import defaults

TRAVEL = {
    "title": "Travel support",
    "text": "The Regional Committee may support the travel of teams that qualify for an "
    "international event, from donations it has received for that purpose.",
}


def build(demo: Demo) -> None:
    with log.acting(user(YOU)):
        _coast(demo.coast)


def _coast(region) -> None:
    today = timezone.localdate()
    BylawsVersion.objects.create(
        region=region,
        number=1,
        state=BylawsVersion.State.ADOPTED,
        proposed_by=user(YOU),
        adopted_on=today - datetime.timedelta(days=10),
        settings=template.DEFAULTS,
        items=[TRAVEL],
        text=template.render(region, template.DEFAULTS, items=[TRAVEL]),
    )
    draft = drafts.new_draft(region, user(YOU))
    draft.settings = {**draft.settings, "chair_term_years": 2}
    draft.text = template.render(region, draft.settings, items=draft.items)
    # Who may stand as chair: fewer than three terms in a row instead of fewer than two.
    rule = defaults.default_graph("chair_stand")
    next(node for node in rule["nodes"] if node["id"] == "limit")["settings"]["value"] = "3"
    draft.rules = {**draft.rules, "chair_stand": rule}
    draft.changed_clauses = template.against_requirements(region, draft)
    draft.feedback_sent_on = today
    draft.save()

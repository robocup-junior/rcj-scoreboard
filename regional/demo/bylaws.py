"""The bylaws of the invented regions: Lantern Coast has adopted a version with an article of
its own and has a draft that was sent for feedback. Marble Valley runs on the defaults."""

import datetime

from django.utils import timezone

from regional.bylaws import drafts, template
from regional.demo import YOU, Demo, user
from regional.models import BylawsVersion

TRAVEL = {
    "title": "Travel support",
    "text": "The Regional Committee may support the travel of teams that qualify for an "
    "international event, from donations it has received for that purpose.",
}


def build(demo: Demo) -> None:
    region = demo.coast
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
    draft.feedback_sent_on = today
    draft.save()

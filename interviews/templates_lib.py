"""Interview templates: the site library, a tournament's own copies, and the interviews made
from them.

A template is a starting point. A copy copies its library template once and an interview copies
its template once; editing a template never touches either. "Update from the library" is the
way back for a copy.
"""

from copy import deepcopy

from django.db import transaction

from documents.rubric import rubric_seed
from interviews.models import SETTING_FIELDS, Interview, InterviewTemplate
from interviews.rubric import sync_interview_rubric

#: What a tournament copy takes from its library template.
TEMPLATE_FIELDS = ("audience", "name", "description", "rubric", *SETTING_FIELDS)


def _take_from(copy: InterviewTemplate, site: InterviewTemplate) -> None:
    for name in TEMPLATE_FIELDS:
        setattr(copy, name, deepcopy(getattr(site, name)))


@transaction.atomic
def copy_to_tournament(tournament, site_templates) -> list[InterviewTemplate]:
    """Editable copies of ``site_templates`` for ``tournament``, linked to their source. A
    library template the tournament already has a copy of is skipped."""
    done = set(
        InterviewTemplate.objects.filter(tournament=tournament, source__isnull=False).values_list(
            "source_id", flat=True
        )
    )
    copies = []
    for site in site_templates:
        if site.pk in done:
            continue
        copy = InterviewTemplate(tournament=tournament, source=site)
        _take_from(copy, site)
        copy.save()
        copies.append(copy)
    return copies


@transaction.atomic
def update_from_library(template: InterviewTemplate) -> None:
    """Replace every setting of the tournament copy with its library template's current state.
    Interviews made from the copy are not touched."""
    if template.source is None:
        raise ValueError("This template was not copied from the library.")
    _take_from(template, template.source)
    template.save()


@transaction.atomic
def add_interview(league, template) -> Interview:
    """The interview of ``league``: a copy of ``template``'s name, description, settings and
    rubric. The caller makes sure the league has none yet."""
    interview = Interview.objects.create(
        league=league,
        template=template,
        name=template.name,
        description=template.description,
        **{name: getattr(template, name) for name in SETTING_FIELDS},
    )
    if template.rubric:
        sync_interview_rubric(interview, deepcopy(template.rubric))
    return interview


def rubric_payload(interview) -> list[dict]:
    """``interview``'s rubric rows as a rubric tree (the payload ``sync_interview_rubric``
    takes): for a template made from an interview and for the setup copy."""
    return rubric_seed(interview.review_blocks.all())

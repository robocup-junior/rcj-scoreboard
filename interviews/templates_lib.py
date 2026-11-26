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
    Interviews made from the copy are not touched. The caller makes sure it has a source."""
    _take_from(template, template.source)
    template.save()


def new_interview_name(league) -> str:
    """ "Interview", or "Interview 2", "Interview 3" ... when the league already has one."""
    taken = set(Interview.objects.filter(league=league).values_list("name", flat=True))
    name, n = "Interview", 1
    while name in taken:
        n += 1
        name = f"Interview {n}"
    return name


def add_empty_interview(league) -> Interview:
    """A new interview of ``league`` with the default settings and no rubric."""
    return Interview.objects.create(league=league, name=new_interview_name(league))


@transaction.atomic
def add_interview(league, template) -> Interview:
    """A new interview of ``league``: a copy of ``template``'s name, description, settings and
    rubric."""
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
    takes), for the setup copy."""
    return rubric_seed(interview.review_blocks.all())

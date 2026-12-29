"""Interview templates: the site library, a tournament's own copies, and the interviews made
from them.

A template is a starting point. A copy copies its library template once and an interview copies
its template once; editing a template never touches either. "Update from the library" is the
way back for a copy.
"""

from copy import deepcopy

from django.db import transaction

from core.web.library_copy import TemplateLibrary
from core.web.library_copy import free_name as _free_name
from documents.rubric import rubric_seed, sync_rubric
from interviews.models import (
    SETTING_FIELDS,
    Interview,
    InterviewBlock,
    InterviewQuestion,
    InterviewTemplate,
)


def sync_interview_rubric(interview, payload) -> None:
    """Diff-sync a validated rubric tree onto ``interview``'s blocks and questions."""
    sync_rubric(
        interview,
        payload,
        block_model=InterviewBlock,
        question_model=InterviewQuestion,
        owner_field="interview",
    )


#: What a tournament copy takes from its library template.
TEMPLATE_FIELDS = ("audience", "name", "description", "rubric", *SETTING_FIELDS)
_LIB = TemplateLibrary(InterviewTemplate, TEMPLATE_FIELDS)


def copy_to_tournament(tournament, site_templates) -> list[InterviewTemplate]:
    return _LIB.copy_to_tournament(tournament, site_templates)


def copy_in_library(site: InterviewTemplate) -> InterviewTemplate:
    return _LIB.copy_in_library(site)


def update_from_library(template: InterviewTemplate) -> None:
    _LIB.update_from_library(template)


def free_name(league, name: str) -> str:
    taken = Interview.objects.filter(league=league).values_list("name", flat=True)
    return _free_name(taken, name, Interview._meta.get_field("name").max_length)


def new_interview(league, template, name="") -> Interview:
    """An unsaved interview of ``league``: empty with the default settings when ``template`` is
    None, else a copy of the template's description and settings, named ``name`` or after the
    template (``free_name``). The caller checks a given name is free."""
    if template is None:
        return Interview(league=league, name=name)
    return Interview(
        league=league,
        template=template,
        name=name or free_name(league, template.name),
        description=template.description,
        **{field: getattr(template, field) for field in SETTING_FIELDS},
    )


@transaction.atomic
def add_interview(league, template) -> Interview:
    """A saved copy of ``template`` in ``league``, its rubric included (the demo seed)."""
    interview = new_interview(league, template)
    interview.save()
    if template.rubric:
        sync_interview_rubric(interview, deepcopy(template.rubric))
    return interview


def rubric_payload(interview) -> list[dict]:
    """``interview``'s rubric rows as a rubric tree (the payload ``sync_interview_rubric``
    takes), for the setup copy."""
    return rubric_seed(interview.review_blocks.all())

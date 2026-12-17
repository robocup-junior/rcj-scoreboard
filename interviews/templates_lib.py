"""Interview templates: the site library, a tournament's own copies, and the interviews made
from them.

A template is a starting point. A copy copies its library template once and an interview copies
its template once; editing a template never touches either. "Update from the library" is the
way back for a copy.
"""

from copy import deepcopy

from django.db import transaction

from core.web.library_copy import library_copy_name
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
    """Editable copies of ``site_templates`` for ``tournament``, linked to their source and carrying
    its ``uid``. A library template the tournament already has a copy of is skipped."""
    done = set(
        InterviewTemplate.objects.filter(tournament=tournament, source__isnull=False).values_list(
            "source_id", flat=True
        )
    )
    copies = []
    for site in site_templates:
        if site.pk in done:
            continue
        copy = InterviewTemplate(tournament=tournament, source=site, uid=site.uid)
        _take_from(copy, site)
        copy.save()
        copies.append(copy)
    return copies


@transaction.atomic
def copy_in_library(site: InterviewTemplate) -> InterviewTemplate:
    """A new site library template ``Copy of <name>`` with the description, settings and rubric of
    ``site``. Linked to nothing: no tournament copy is a copy of it."""
    taken = InterviewTemplate.objects.filter(tournament__isnull=True).values_list("name", flat=True)
    copy = InterviewTemplate()
    _take_from(copy, site)
    copy.name = library_copy_name(
        taken, site.name, InterviewTemplate._meta.get_field("name").max_length
    )
    copy.save()
    return copy


@transaction.atomic
def update_from_library(template: InterviewTemplate) -> None:
    """Replace every setting of the tournament copy with its library template's current state.
    Interviews made from the copy are not touched. The caller makes sure it has a source."""
    _take_from(template, template.source)
    template.save()


def free_name(league, name: str) -> str:
    """``name``, or ``name (2)``, ``name (3)`` and so on: the first that no interview of
    ``league`` has (any case)."""
    taken = {
        n.lower() for n in Interview.objects.filter(league=league).values_list("name", flat=True)
    }
    candidate, n = name, 1
    while candidate.lower() in taken:
        n += 1
        suffix = f" ({n})"
        candidate = name[: Interview._meta.get_field("name").max_length - len(suffix)] + suffix
    return candidate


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

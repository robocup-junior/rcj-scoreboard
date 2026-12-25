"""Interview templates: the site library with the tournaments' copies, and the interviews made from
them. An interview copies its template once; editing the template never touches it."""

from core.library import Library
from core.names import free_name_in
from interviews.models import SETTING_FIELDS, Interview, InterviewTemplate


class TemplateLibrary(Library):
    model = InterviewTemplate
    fields = ("audience", "name", "description", "rubric", *SETTING_FIELDS)
    identity = ("uid",)


LIBRARY = TemplateLibrary()


def new_interview(league, template, name="") -> Interview:
    """An unsaved interview of ``league``: empty with the default settings when ``template`` is
    None, else a copy of the template's description and settings, named ``name`` or after the
    template (numbered when the league has one of that name). The caller checks a given name is free."""
    if template is None:
        return Interview(league=league, name=name)
    return Interview(
        league=league,
        template=template,
        name=name or free_name_in(Interview.objects.filter(league=league), template.name),
        description=template.description,
        **{field: getattr(template, field) for field in SETTING_FIELDS},
    )

"""The names of the built-in roles in the reader's language.

A role is stored under its English name, which an organizer may change. Only a name that is still
the built-in one is translated; a changed name shows as the organizer wrote it.
"""

from django.utils.translation import pgettext_lazy

_BUILT_IN = {
    "Rescue committee": pgettext_lazy("role", "Rescue committee"),
    "Rescue judge": pgettext_lazy("role", "Rescue judge"),
    "Rescue: Robot inspector": pgettext_lazy("role", "Rescue: Robot inspector"),
    "Rescue: Document reviewer": pgettext_lazy("role", "Rescue: Document reviewer"),
    "Rescue: Interviewer": pgettext_lazy("role", "Rescue: Interviewer"),
    "OnStage committee": pgettext_lazy("role", "OnStage committee"),
    "OnStage judge": pgettext_lazy("role", "OnStage judge"),
    "OnStage: Document reviewer": pgettext_lazy("role", "OnStage: Document reviewer"),
    "Soccer committee": pgettext_lazy("role", "Soccer committee"),
    "Soccer: Robot inspector": pgettext_lazy("role", "Soccer: Robot inspector"),
    "Soccer: Document reviewer": pgettext_lazy("role", "Soccer: Document reviewer"),
    "Soccer: Interviewer": pgettext_lazy("role", "Soccer: Interviewer"),
    "Soccer: Referee": pgettext_lazy("role", "Soccer: Referee"),
    # What a stored wish calls the offer to referee and the offer to help.
    "Referee": pgettext_lazy("role", "Referee"),
    "Volunteer": pgettext_lazy("role", "Volunteer"),
}


def shown_role_name(name: str) -> str:
    """A role's stored ``name`` as the reader sees it."""
    return str(_BUILT_IN.get(name, name))


def shown_role_label(role) -> str:
    """``role.label`` as the reader sees it: the league's short name in front, if any."""
    name = shown_role_name(role.name)
    return f"{role.league.abbrev} {name}" if role.league_id else name

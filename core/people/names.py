"""The names of the built-in roles in the reader's language.

A role is stored under its name in the tournament's main language, which an organizer may change.
Readers get the organizers' translation of it (``core.i18n.content``), else the app's for a name
that is still the built-in one, else the stored name.
"""

from django.utils.translation import override, pgettext_lazy

from core.i18n import content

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


def built_in_role_name(name: str, language: str) -> str:
    """The app's own translation of a stored role ``name``, or "" for an organizer's name."""
    with override(language):
        return str(_BUILT_IN.get(name, ""))


def shown_role_name(name: str) -> str:
    """A role's stored ``name`` as the reader sees it, where only the name is known."""
    return str(_BUILT_IN.get(name, name))


def shown_role(role, tournament=None) -> str:
    """``role``'s name as the reader sees it: the organizers' translation, else the app's. Where
    the organizers' one is out of date it is the main text, as for every other text."""
    if content.for_reader(role, "name", tournament):
        return content.shown(role, "name", tournament)
    return shown_role_name(role.name)


def shown_role_label(role, tournament=None) -> str:
    """``role.label`` as the reader sees it: the league's short name in front, if any."""
    name = shown_role(role, tournament)
    return f"{role.league.abbrev} {name}" if role.league_id else name

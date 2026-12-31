"""What an accepted volunteer does next, as the "Accepted" mail says it: it follows from the kind
of event, where they live and what they asked for."""

from django.utils.translation import gettext

from core.people.registration import cvent_sends, local_volunteer, offered


def after_acceptance(person) -> str:
    """One text, in the language that is active."""
    tournament = person.tournament
    lines = []
    if offered(tournament):
        if person.travelling_with_team:
            lines.append(gettext("Please register with your team."))
        elif local_volunteer(person):
            lines.append(gettext("The local organizers will write to you about registration."))
        else:
            lines.append(
                gettext(
                    "Next, you will get an email from Cvent, the RoboCup registration system, "
                    "with a link to register."
                )
            )
    if tournament.accommodation_enabled and person.accommodation_support:
        lines.append(
            gettext(
                "You asked for accommodation support. We will send you a separate form for it, "
                "so please don't book anything you can't cancel yet."
            )
        )
    if tournament.visa_letters_offered and person.visa_letter:
        if cvent_sends(tournament) and person.travelling_with_team:
            lines.append(
                gettext(
                    "Please ask for your visa invitation letter through your team's registration."
                )
            )
        else:
            lines.append(gettext("We will write to you again about your visa invitation letter."))
    return " ".join(lines)

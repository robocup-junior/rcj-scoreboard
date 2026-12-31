"""Who sees, uses and changes the message templates, and what each is for.

The organizers' templates are for everyone who writes emails. A league committee and the LOC add
their own. Everyone who emails volunteers sees and uses all templates for volunteers; one for teams
is seen by its group and the organizers. Only its group and the organizers change a template.
"""

from django.db.models import Q

from core.mail.models import MailTemplate
from core.people.approvers import on_loc
from core.roles import Cap, Sport

Purpose, Topic = MailTemplate.Purpose, MailTemplate.Topic
LOC_OWNER = "loc"
#: The topics whose emails go to volunteers.
VOLUNTEER_TOPICS = tuple(topic for topic in Topic if topic != Topic.TEAMS)

_TOPICS = {
    Purpose.HANDIN_REMINDER: Topic.TEAMS,
    Purpose.CVENT_INVITED: Topic.REGISTRATION,
    Purpose.CVENT_REGISTERED: Topic.REGISTRATION,
    Purpose.REGISTRATION_REMINDER: Topic.REGISTRATION,
    Purpose.VISA_LETTER: Topic.REGISTRATION,
    Purpose.ACCOMMODATION_FORM: Topic.ACCOMMODATION,
    Purpose.ACCOMMODATION_REMINDER: Topic.ACCOMMODATION,
    Purpose.ACCOMMODATION_CONFIRMED: Topic.ACCOMMODATION,
    Purpose.BED_WAITLISTED: Topic.ACCOMMODATION,
    Purpose.CHECKIN_TOMORROW: Topic.ONSITE,
    Purpose.CHECKIN_MISSING: Topic.ONSITE,
    Purpose.ROLE_ASSIGNED: Topic.VOLUNTEERS,
    Purpose.NOTICE_CHANGED: Topic.VOLUNTEERS,
}


def topic_of(template) -> str:
    """What ``template`` is for; a saved text of the volunteer flow not named above is about the
    application."""
    if template.purpose:
        return _TOPICS.get(template.purpose, Topic.APPLICATIONS)
    return template.topic


class TemplateAccess:
    """What one user may do with the templates of ``tournament``."""

    def __init__(self, user, tournament, staff):
        self.user, self.tournament = user, tournament
        caps = staff.caps()
        self.organizer = Cap.TOURNAMENT_SETTINGS in caps or Cap.TOURNAMENT_VOLUNTEERS_MANAGE in caps
        self.loc = on_loc(user, tournament)
        self.sports = [s.value for s in Sport if Cap.MAIL_TEMPLATES_MANAGE in staff.caps(None, s)]
        self.groups = [*self.sports, *([LOC_OWNER] if self.loc else [])]

    @property
    def topics(self) -> list[tuple[str, str]]:
        """The topics the user writes about: the LOC writes to volunteers alone."""
        teams = self.organizer or bool(self.sports)
        return [(t.value, t.label) for t in Topic if teams or t != Topic.TEAMS]

    @property
    def owner(self) -> str:
        """Whose a template is that the user saves."""
        return "" if self.organizer or not self.groups else self.groups[0]

    def visible(self):
        """The templates the user may use: the site's, the organizers', their own groups' and
        every group's for volunteers."""
        ours = Q(tournament=self.tournament)
        if not self.organizer:
            own = Q(owner__in=["", *self.groups]) | Q(created_by=self.user)
            ours &= own | Q(topic__in=VOLUNTEER_TOPICS)
        rows = MailTemplate.objects.filter(ours | Q(tournament=None)).select_related("created_by")
        topics = {value for value, _ in self.topics}
        return [row for row in rows if topic_of(row) in topics]

    def may_change(self, template) -> bool:
        """Whether the user may edit or delete ``template``, which they see. The texts the app
        sends to volunteers are the organizers'; the document reminder is every committee's."""
        if template.is_system or template.tournament_id != self.tournament.pk:
            return False
        if self.organizer:
            return True
        if template.purpose:
            return topic_of(template) == Topic.TEAMS and bool(self.sports)
        return template.owner in self.groups or template.created_by_id == self.user.pk

    def owner_label(self, template) -> str:
        if template.tournament_id is None:
            return "Built in"
        if template.owner == LOC_OWNER:
            return "LOC"
        if template.owner in set(Sport):
            return f"{Sport(template.owner).label} committee"
        return "Organizers"

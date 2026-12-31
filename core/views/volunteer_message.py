"""Email volunteers: an email written by hand, or from a template, to the volunteers someone
picks (``core.people.messages`` has who may write to whom). The volunteer lists open it with their
ticked rows."""

from functools import cached_property

from django.contrib import messages
from django.shortcuts import redirect, render
from django.views.generic import TemplateView

from core.forms.volunteer_message import VolunteerMessageForm
from core.ids import parse_pk
from core.mail.template_access import VOLUNTEER_TOPICS, TemplateAccess, topic_of
from core.mixins import RoleRequiredMixin
from core.people.accommodation_models import AccommodationRequest
from core.people.approvers import is_exec, on_loc
from core.people.messages import (
    NOT_TOLD,
    VALUES,
    committee_sports,
    is_closed,
    quick_groups,
    reachable,
    send,
    without_value,
    writes_to_volunteers,
    written,
)
from core.people.rejection_notice import open_rejection_notices
from core.roles import Cap
from core.web.widgets import PickGroup

#: The names of the ticks in the volunteer lists that hold volunteers; Accommodation's hold
#: requests.
TICKS = ("people", "cvent_people", "volunteers")


class VolunteerMessageView(RoleRequiredMixin, TemplateView):
    """GET writes a new email (``?to=`` picks people, ``?template=`` the text). POST without a
    ``step`` comes from a list with its ticks; ``preview`` shows the email before ``send``, and
    ``edit`` goes back to writing."""

    template_name = "people/message.html"
    required_role = "the organizers, the league committees, the LOC and those with a role that emails volunteers"

    def has_required_role(self, user, tournament) -> bool:
        return writes_to_volunteers(user, tournament, self.staff)

    @cached_property
    def everyone(self) -> bool:
        return is_exec(self.staff) or on_loc(self.request.user, self.tournament)

    @cached_property
    def own_templates(self) -> bool:
        """Whether they keep templates; whoever only has a role that emails volunteers uses
        those of the others."""
        return self.everyone or bool(committee_sports(self.staff))

    @cached_property
    def people(self):
        return reachable(self.request.user, self.tournament, self.staff)

    @cached_property
    def templates(self) -> list:
        """The templates for volunteers that are sent by hand, by topic and name."""
        order = {topic: i for i, topic in enumerate(VOLUNTEER_TOPICS)}
        access = TemplateAccess(self.request.user, self.tournament, self.staff)
        rows = [t for t in access.visible() if not t.purpose and topic_of(t) in order]
        for row in rows:
            row.owner_words = access.owner_label(row)
        return sorted(rows, key=lambda t: (order[t.topic], t.name.casefold()))

    def picked(self, ids) -> list[int]:
        """Those of ``ids`` the user may write to; someone not accepted or withdrawn only alone.
        The others are counted and not named: why someone is left out can be news to the reader."""
        alone = len(ids) == 1
        kept = [p.pk for p in self.people if p.pk in ids and (alone or not is_closed(p))]
        self.tell_left_out(len(ids) - len(kept))
        return kept

    def tell_left_out(self, count) -> None:
        if count:
            messages.warning(
                self.request, f"{_volunteers(count)} left out: you can't email them from here."
            )

    def ticked(self, data) -> list[int]:
        ids = {pk for name in TICKS for value in data.getlist(name) if (pk := parse_pk(value))}
        if beds := [pk for pk in map(parse_pk, data.getlist("bed")) if pk]:
            ids |= set(
                AccommodationRequest.objects.filter(
                    pk__in=beds, person__tournament=self.tournament
                ).values_list("person_id", flat=True)
            )
        return self.picked(ids)

    def get(self, request, *args, **kwargs):
        wanted = {pk for value in request.GET.getlist("to") if (pk := parse_pk(value))}
        initial = {"to": self.picked(wanted)}
        pk = parse_pk(request.GET.get("template"))
        if template := next((t for t in self.templates if t.pk == pk), None):
            initial |= {"subject": template.subject, "html_body": template.html_body}
        form = VolunteerMessageForm(people=self.people, initial=initial)
        return self.write(form, template=template)

    def post(self, request, *args, **kwargs):
        step = request.POST.get("step")
        if step not in ("preview", "send", "edit"):
            initial = {"to": self.ticked(request.POST)}
            return self.write(VolunteerMessageForm(people=self.people, initial=initial))
        form = VolunteerMessageForm(request.POST, people=self.people)
        if not form.is_valid():
            return self.write(form, status=422)
        if step == "edit":
            return self.write(form)
        return self.preview(form) if step == "preview" else self.send(form)

    def write(self, form, *, template=None, status=200):
        groups: dict[str, list] = {}
        for row in self.templates:
            label = f"{row.name} ({row.owner_words})" if row.owner else row.name
            groups.setdefault(row.get_topic_display(), []).append((row.pk, label))
        context = self.get_context_data(
            form=form,
            template_choices=[(PickGroup(name), rows) for name, rows in groups.items()],
            template_picked=template.pk if template else "",
            template_texts={
                str(t.pk): {"subject": t.subject, "html_body": t.html_body} for t in self.templates
            },
            topic_choices=[(topic.value, topic.label) for topic in VOLUNTEER_TOPICS],
            quick_groups=quick_groups(self.request.user, self.tournament, self.staff, self.people),
            values=[(f"${{{name}}}", words) for name, words in VALUES.items()],
            to_league_only=self.own_templates and not self.everyone,
            own_templates=self.own_templates,
        )
        return render(self.request, self.template_name, context, status=status)

    def preview(self, form, *, failed=()):
        """The email as it goes out; with ``failed``, those it did not reach, to send it again."""
        subject, html = form.cleaned_data["subject"], form.cleaned_data["html_body"]
        people = list(failed) or form.recipients()
        empty = without_value(people, subject, html)
        context = self.get_context_data(
            form=form,
            people=people,
            sample=written(people[0], subject, html),
            empty_values=[(VALUES[name], count) for name, count in empty.items()],
            not_told=sum(person.standing == NOT_TOLD for person in people),
            failed=failed,
            closed=is_closed(people[0]),
            notice_open=open_rejection_notices(self.tournament).filter(person=people[0]).exists(),
        )
        return render(self.request, "people/message_preview.html", context)

    def send(self, form):
        done = send(
            form.cleaned_data["to"],
            self.tournament,
            subject=form.cleaned_data["subject"],
            html=form.cleaned_data["html_body"],
            key=str(form.cleaned_data["key"]),
            by=self.request.user,
        )
        if done.sent:
            messages.success(self.request, f"Email sent to {_volunteers(done.sent)}.")
        if done.waiting:
            messages.info(
                self.request,
                f"The email to {_volunteers(done.waiting)} is sent in the next few minutes.",
            )
        if done.before:
            messages.info(
                self.request, f"This email was sent to {_volunteers(done.before)} already."
            )
        self.tell_left_out(done.left_out)
        if done.failed:
            failed = {person.pk for person in done.failed}
            return self.preview(form, failed=[p for p in self.people if p.pk in failed])
        log = Cap.MAIL_SEND in self.staff.caps() or on_loc(self.request.user, self.tournament)
        page = "tournament:mail_outgoing" if log else "tournament:mail_volunteers"
        return redirect(page, slug=self.tournament.slug)


def _volunteers(count) -> str:
    return "1 volunteer" if count == 1 else f"{count} volunteers"

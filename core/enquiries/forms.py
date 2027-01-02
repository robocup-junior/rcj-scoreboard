"""The forms of enquiries: asking (the contact page), answering and sorting (staff), handing a
question to a tournament (site admins), and choosing the tournament's mailbox (organizers)."""

from django import forms
from django.contrib.auth import get_user_model
from django.utils import timezone
from django.utils.translation import gettext, pgettext
from django.utils.translation import gettext_lazy as _

from core.concurrency import ModelForm
from core.enquiries.access import assignment_scopes
from core.enquiries.mailboxes import accounts_for
from core.enquiries.models import Enquiry, EnquiryMailbox
from core.enquiries.questions import TOPICS
from core.models import League, Tournament
from core.web.widgets import PickList

#: The longest text a form takes. An e-mail may be longer (``service.MAX_BODY``).
MESSAGE_MAX = 5000
#: What the contact page posts for "None / other". No slug has a "/", and an empty value would
#: read like no choice at all.
NO_TOURNAMENT = "none/other"


def _message_field(label: str, help_text: str = "", rows: int = 6) -> forms.CharField:
    return forms.CharField(
        label=label,
        max_length=MESSAGE_MAX,
        widget=forms.Textarea(attrs={"rows": rows}),
        help_text=help_text,
    )


def _sport_choices(tournament) -> list[tuple[str, str]]:
    """The sports ``tournament`` has leagues in, in the site's order; every sport when it has
    no league yet."""
    has = set(tournament.leagues.values_list("league_type", flat=True))
    choices = League.Type.ordered_choices()
    return [(value, label) for value, label in choices if value in has] or list(choices)


def _league_needs_sport(form) -> None:
    """An enquiry about a league names the league; any other names none."""
    data = form.cleaned_data
    if data.get("category") != Enquiry.Category.LEAGUE:
        data["sport"] = ""
    elif not data.get("sport"):
        form.add_error("sport", _("Choose the league."))


class ContactForm(forms.Form):
    """The contact page's form. ``tournaments`` are those the sender may write to. Someone signed
    in is asked for no name or address. ``website`` is a trap for programs that fill every field:
    people do not see it, and a message that fills it is dropped."""

    tournament = forms.ChoiceField(
        label=_("Which tournament is it about?"),
        error_messages={"required": _("Choose a tournament or “None / other”.")},
        # Nothing is ticked when the tournament chosen before takes no questions any more.
        widget=PickList(
            single=True,
            start_empty=True,
            empty=_("Nothing chosen"),
            label=_("Which tournament is it about?"),
        ),
        help_text=_(
            "Pick “None / other” for a general question, for example how to become a volunteer "
            "or trouble with signing in."
        ),
    )
    category = forms.ChoiceField(
        label=_("What is it about?"),
        choices=list(TOPICS.items()),
        initial=Enquiry.Category.GENERAL,
        widget=PickList(single=True, label=_("What is it about?")),
    )
    name = forms.CharField(label=_("Your name"), max_length=200)
    email = forms.EmailField(label=_("Your e-mail address"), max_length=254)
    message = _message_field(_("Your message"))
    website = forms.CharField(
        label=_("Website (leave this empty)"),
        required=False,
        max_length=200,
        widget=forms.TextInput(attrs={"tabindex": "-1", "autocomplete": "off"}),
    )

    def __init__(self, *args, tournaments, user, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournaments = {tournament.slug: tournament for tournament in tournaments}
        self.fields["tournament"].choices = [
            *((slug, tournament.name) for slug, tournament in self.tournaments.items()),
            (NO_TOURNAMENT, _("None / other")),
        ]
        if user.is_authenticated:
            del self.fields["name"], self.fields["email"]

    def clean_tournament(self):
        """The tournament itself; None for "None / other"."""
        return self.tournaments.get(self.cleaned_data["tournament"])

    @property
    def is_trapped(self) -> bool:
        """A program filled the hidden field."""
        return bool((self.data.get("website") or "").strip())


class MessageForm(forms.Form):
    """What the staff write on an enquiry: a reply to the asker, or a note for the staff."""

    body = _message_field(_("Text"), rows=6)


class HandOverForm(forms.Form):
    """Which tournament takes a question sent without one."""

    tournament = forms.ModelChoiceField(
        Tournament.objects.filter(is_archived=False).order_by("-start_date", "name"),
        label=_("Tournament"),
        empty_label=None,
        widget=PickList(single=True, label=_("Tournament")),
        error_messages={"required": _("Choose the tournament.")},
    )
    note = forms.CharField(
        label=_("Note for the organizers (optional)"),
        required=False,
        max_length=MESSAGE_MAX,
        widget=forms.Textarea(attrs={"rows": 2}),
    )


class EnquiryUpdateForm(ModelForm):
    """Sorting an enquiry: its status, who works on it, and what it is about."""

    class Meta:
        model = Enquiry
        fields = ("status", "assignee", "category", "sport")
        labels = {
            "status": _("Status"),
            "assignee": _("Assigned to"),
            "category": _("Category"),
            "sport": _("League"),
        }
        widgets = {
            "status": PickList(single=True, label=_("Status")),
            "assignee": PickList(single=True, label=_("Assigned to")),
            "category": PickList(single=True, label=_("Category")),
            "sport": PickList(single=True, label=_("League")),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        tournament = self.instance.tournament
        self._saved = (self.instance.assignee_id, self.instance.category, self.instance.sport)
        self.fields["sport"].choices = [
            ("", pgettext("league", "None")),
            *_sport_choices(tournament),
        ]
        self.fields["sport"].required = False

        # Validate against the proposed league, not the one the enquiry is leaving.
        scopes = assignment_scopes(self.instance)
        sport = self["sport"].value() if self["category"].value() == Enquiry.Category.LEAGUE else ""
        allowed = [user.pk for user, sports in scopes.items() if sport in sports]
        if self.instance.assignee_id:
            allowed.append(self.instance.assignee_id)  # clean() checks whether it may be kept
            scopes.setdefault(self.instance.assignee, [])
        assignee = self.fields["assignee"]
        assignee.queryset = get_user_model().objects.filter(pk__in=allowed)
        # Render the other leagues' managers too, so changing league needs no round-trip.
        self.assignee_scopes = {user.pk: sports for user, sports in scopes.items()}
        assignee.widget.choices = [("", gettext("Nobody"))] + [
            (user.pk, user.get_full_name() or user.email)
            for user in sorted(scopes, key=lambda user: user.email)
        ]

    def clean(self):
        _league_needs_sport(self)
        data = self.cleaned_data
        assignee = data.get("assignee")
        if assignee is None or "category" not in data or self.has_error("sport"):
            return data
        after = (assignee.pk, data["category"], data.get("sport") or "")
        if after == self._saved:
            return data  # kept as it was, also after the assignee lost the role
        if after[2] not in self.assignee_scopes[assignee.pk]:
            name = assignee.get_full_name() or assignee.email
            self.add_error(
                "assignee",
                gettext(
                    "%(name)s does not see this enquiry. Choose someone who manages volunteers in "
                    "its league, or Nobody."
                )
                % {"name": name},
            )
        return data

    def save(self, commit=True):
        if self.instance.assignee_id != self._saved[0]:
            # The new assignee's turn starts now, and the timed release before it is history.
            self.instance.assigned_at = timezone.now()
            self.instance.unassigned_from = None
        return super().save(commit)


class EnquiryMailboxForm(ModelForm):
    """Which of the deployment's mailboxes the tournament reads. The sign-in of a mailbox is in
    the deployment's settings, so this form has no server, user name or password."""

    class Meta:
        model = EnquiryMailbox
        fields = ("address", "takes_unknown_senders")

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        known = accounts_for(self.instance.tournament_id)
        if self.instance.address not in known:
            self.initial["address"] = ""
        self.fields["address"] = forms.ChoiceField(
            label=_("Read this mailbox"),
            required=False,
            choices=[("", _("None: e-mails are not read")), *((a, a) for a in known)],
            widget=PickList(single=True, label=_("Read this mailbox")),
            help_text=_(
                "E-mails sent to this address become enquiries. Replies name it as the "
                "address to answer to."
            ),
        )

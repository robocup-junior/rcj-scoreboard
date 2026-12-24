"""The contact page ``/contact/``: one form for everybody, signed in or not, to one tournament or,
with "None / other", to the site admins. Someone signed in finds their earlier questions and the
answers below it.

It opens an enquiry (``core.enquiries.service.open_enquiry``). Only a question without a
tournament sends an e-mail, to the site admins.
"""

from urllib.parse import urlencode

from django.contrib import messages
from django.db import transaction
from django.db.models import Q
from django.shortcuts import redirect
from django.urls import reverse
from django.utils import translation
from django.utils.translation import gettext
from django.utils.translation import gettext_lazy as _
from django.views.generic import TemplateView, View
from django_ratelimit.core import is_ratelimited

from core.archive import lock_tournament
from core.enquiries import service, site
from core.enquiries.forms import ContactForm
from core.enquiries.models import Enquiry
from core.enquiries.questions import earlier_questions
from core.mixins import OwnRecordVisibleMixin, PublicOrMemberMixin
from core.models import Tournament
from core.people.checklist import step_label
from core.ratelimit import client_ip
from core.scopes import linked_tournaments, tournaments_visible_to
from core.views.volunteer_form import SUBMIT_RATE, SUBMIT_RATELIMIT_GROUP
from core.web.current_things import is_over

CONTACT_RATELIMIT_GROUP = "core.enquiries.contact"
#: Messages one network address may send without signing in.
CONTACT_RATE = "5/h"
TOO_MANY = _("You sent too many messages. Try again in an hour.")

#: What a question about a checklist step is about.
STEP_TOPICS = {
    "cvent": Enquiry.Category.REGISTRATION,
    "accommodation": Enquiry.Category.ACCOMMODATION,
}


def contact_url(slug: str = "", step: str = "") -> str:
    query = {key: value for key, value in (("tournament", slug), ("step", step)) if value}
    return reverse("core:contact") + (f"?{urlencode(query)}" if query else "")


def _reachable(request) -> Q:
    """The tournaments the sender may write to: public ones, those they are linked to, and those
    with a volunteer record of theirs, also a declined one."""
    user = request.user
    reachable = Q(is_public=True)
    if user.is_authenticated:
        reachable |= Q(pk__in=linked_tournaments(user, request).values("pk"))
        reachable |= Q(pk__in=user.person_records.values("tournament"))
    return reachable


class ContactView(TemplateView):
    """``?tournament=<slug>`` preselects a tournament the sender may write to; any other slug is
    ignored without a word. ``?step=<key>`` names the checklist step the question is about.
    Guarded by a budget per hour (per account, else per network address) and by a field people
    do not see: a message that fills it is dropped, and the sender is told it was sent."""

    template_name = "enquiries/contact.html"

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.slug = request.GET.get("tournament", "")
        self.step = request.GET.get("step", "")

    def _tournaments(self) -> tuple[list, Tournament | None]:
        """Those to choose from, and the archived one the link names, if any."""
        request = self.request
        named = {self.slug, request.POST.get("tournament", "")} - {""}
        reachable = _reachable(request)
        if named:
            reachable |= Q(
                slug__in=named, pk__in=tournaments_visible_to(request.user, request).values("pk")
            )
        rows = Tournament.objects.filter(reachable, Q(is_archived=False) | Q(slug__in=named))
        rows = list(rows.order_by("start_date", "name"))
        closed = next((t for t in rows if t.is_archived and t.slug == self.slug), None)
        open_ones = [t for t in rows if not t.is_archived and (t.slug in named or not is_over(t))]
        return open_ones, closed

    def _page(self, *, bound: bool, status=200, form=None, closed=None):
        user = self.request.user
        if form is None:
            tournaments, closed = self._tournaments()
            form = ContactForm(
                self.request.POST if bound else None,
                tournaments=tournaments,
                user=user,
                initial={
                    "tournament": self.slug
                    if any(t.slug == self.slug for t in tournaments)
                    else "",
                    "category": STEP_TOPICS.get(self.step, Enquiry.Category.GENERAL),
                },
            )
        context = {
            "form": form,
            "closed": closed,
            "about": self._about(form.tournaments.get(self.slug)),
            "questions": earlier_questions(user) if user.is_authenticated else [],
            "sign_in_url": f"{reverse('accounts:login')}?{urlencode({'next': self.request.get_full_path()})}",
        }
        return self.render_to_response(self.get_context_data(**context), status=status)

    def _about(self, tournament) -> str:
        return step_label(tournament, self.step) if tournament and self.step else ""

    def get(self, request, *args, **kwargs):
        return self._page(bound=False)

    def _over_budget(self) -> bool:
        signed_in = self.request.user.is_authenticated
        return is_ratelimited(
            self.request,
            group=SUBMIT_RATELIMIT_GROUP if signed_in else CONTACT_RATELIMIT_GROUP,
            key="user" if signed_in else client_ip,
            rate=SUBMIT_RATE if signed_in else CONTACT_RATE,
            method="POST",
            increment=True,
        )

    def post(self, request, *args, **kwargs):
        user = request.user
        if self._over_budget():
            messages.error(request, TOO_MANY)
            return self._page(bound=True, status=429)
        tournaments, closed = self._tournaments()
        form = ContactForm(request.POST, tournaments=tournaments, user=user)
        if not form.is_trapped:
            if not form.is_valid():
                return self._page(bound=True, form=form, closed=closed)
            self._open(form.cleaned_data)
        messages.success(
            request,
            gettext("Sent. The answer comes by e-mail to %(email)s and shows on this page.")
            % {"email": user.email}
            if user.is_authenticated
            else gettext("Sent. The answer comes by e-mail."),
        )
        return redirect(contact_url(self.slug if self.slug in form.tournaments else ""))

    def _open(self, data) -> None:
        user = self.request.user
        tournament = data["tournament"]
        signed_in = user.is_authenticated
        with translation.override("en"):  # the subject is for the staff
            about = self._about(tournament if tournament and tournament.slug == self.slug else None)
        asked = {
            "body": data["message"],
            "subject": service.subject_about(about),
            "step": self.step if about else "",
        }
        if signed_in:
            asked |= {
                "source": Enquiry.Source.QUESTION,
                "from_name": user.get_full_name(),
                "from_email": user.email,
                "asker": user,
            }
        else:
            asked |= {
                "source": Enquiry.Source.FORM,
                "from_name": data["name"],
                "from_email": data["email"],
            }
        if tournament is None:
            enquiry = service.open_enquiry(None, category=data["category"], **asked)
            site.tell_site_admins(enquiry)
            return
        with transaction.atomic():
            lock_tournament(tournament.pk)
            if signed_in:
                person = tournament.people.filter(user=user).first()
                filed = service.league_of(person, data["category"])
            else:
                # The address proves nothing, so it does not choose who reads the message.
                person = service.person_with_address([tournament], data["email"])
                filed = {"category": data["category"]}
            service.open_enquiry(tournament, person=person, **filed, **asked)


class _ToContactPage(View):
    def get(self, request, *args, **kwargs):
        return redirect(contact_url(self.tournament.slug, request.GET.get("step", "")))


class ContactRedirectView(PublicOrMemberMixin, _ToContactPage):
    """``/t/<slug>/contact/``: the address in e-mails already sent."""


class VolunteerAskRedirectView(OwnRecordVisibleMixin, _ToContactPage):
    """``/t/<slug>/volunteer/ask/``: where volunteers asked before the one contact page."""

    def dispatch(self, request, *args, **kwargs):
        self.ensure_visible(request)  # first: a missing slug must answer like a private one
        return super().dispatch(request, *args, **kwargs)

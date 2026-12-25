"""Referee self-join: ``/join/`` takes a code, ``/join/<code>/`` signs the caller up.

A valid code is a credential, so only failed lookups count against the caller's IP:
a crowd of referees on the event's shared network never throttles itself, but guessing does.
"""

from functools import cached_property, lru_cache

import segno
from django import forms
from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.db import IntegrityError
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.safestring import SafeString, mark_safe
from django.views.generic import TemplateView, View
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.archive import TournamentArchived
from core.archive_views import TournamentLockedPostMixin
from core.forms.join import REGISTRATION_FIELDS, ApplicationForm, JoinLinkForm
from core.forms.person_fields import DIETARY_FIELDS
from core.mixins import CapabilityRequiredMixin
from core.models import JoinLink, Tournament, normalize_join_code
from core.people.applications import WAITING, applicant_person
from core.people.approval import Rejected
from core.people.consent import earlier_answers
from core.people.default_roles import in_role_order, is_committee
from core.people.join_links import forget_default
from core.people.models import Person
from core.people.slot_manager import NoJoinLinksMixin, slot_manager_url
from core.people.submit import State, submit_application
from core.ratelimit import client_ip
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.post_actions import PostActions
from soccer.models import Referee

MISS_RATE = "20/h"
_RATELIMIT_GROUP = "core.join.miss"


@lru_cache(maxsize=128)
def qr_svg(url, *, title) -> SafeString:
    """An inline SVG QR code for ``url``, styled by ``.join-qr-svg``.

    ``title`` is its accessible name; a page can show more than one code, so say
    which link it is. Cached: a public tournament page draws the same code on every view.
    """
    qr = segno.make(url, error="m")
    # Safe: segno emits only path data for the modules plus the title, which it escapes.
    svg = qr.svg_inline(
        scale=4, border=4, light="#fff", omitsize=True, svgclass="join-qr-svg", title=title
    )
    return mark_safe(svg)


def link_role_labels(link) -> list[str]:
    """The labels of the roles ``link`` names, in role order. A link that approves at once never
    gives a committee role (``core.people.submit``), so it does not name one either."""
    roles = link.roles.all()
    if link.approves_at_once:
        roles = [role for role in roles if not is_committee(role)]
    return [role.label for role in in_role_order(roles)]


def join_link_context(request, link) -> dict:
    """Template context for one join link: its URL, QR code, code and preset roles."""
    url = request.build_absolute_uri(reverse("core:join_code", args=[link.code]))
    return {
        "link": link,
        "url": url,
        "entry_url": request.build_absolute_uri(reverse("core:join")),
        "code": link.code,
        "qr_svg": qr_svg(url, title=f"QR code for the join link {link.label}"),
        "roles": link_role_labels(link),
    }


def join_links(request, tournament) -> list[dict]:
    """Every join link of the tournament, on or off, as template contexts."""
    links = tournament.join_links.prefetch_related("roles")
    return [join_link_context(request, link) for link in links]


class JoinCodeForm(forms.Form):
    code = forms.CharField(
        label="Join code",
        max_length=20,
        help_text="The 8-character code your organizer shared, e.g. 7KQ2M9XA.",
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocapitalize": "characters", "spellcheck": "false"}
        ),
    )

    def clean_code(self):
        code = normalize_join_code(self.cleaned_data["code"])
        if code is None:
            raise forms.ValidationError("A join code is 8 letters and digits.")
        return code


class JoinCodeEntryView(TemplateView):
    """``/join/?code=…`` hops to ``/join/<code>/``; without a code it shows the entry form."""

    template_name = "join/enter_code.html"

    def get(self, request, *args, **kwargs):
        form = JoinCodeForm(request.GET) if "code" in request.GET else JoinCodeForm()
        if form.is_bound and form.is_valid():
            return redirect("core:join_code", code=form.cleaned_data["code"])
        return self.render_to_response(self.get_context_data(form=form))


class JoinView(FormView):
    """``/join/<code>/``: a join link opens the volunteer form with its preset roles. Signing up
    sends a request, unless the link auto-approves.

    The request is decided like any volunteer request: hosts, committees and (if the tournament
    allows it) other volunteers and referees, each limited to the roles they may give. A link
    marked auto-approve skips that: the caller gets the preset roles now (and becomes a referee
    if the link enlists referees).
    """

    template_name = "join/form.html"
    form_class = ApplicationForm

    def dispatch(self, request, *args, **kwargs):
        # Before any lookup, so a signed-out caller learns nothing about the code.
        if not request.user.is_authenticated:
            return redirect_to_login(request.get_full_path())
        code = normalize_join_code(kwargs["code"])
        if code is not None and code != kwargs["code"]:
            return redirect("core:join_code", code=code)
        if self._is_limited(increment=False):
            return self._limited()
        if self.link is None:
            if self._is_limited(increment=True):  # this miss went over the limit
                return self._limited()
            return render(request, "join/invalid.html", status=404)
        if self.tournament.uses_slot_manager:
            # The tournament's people come from the slot manager: no join link works here, so
            # nothing is shown, asked or created, whatever the link's own switches say.
            return render(
                request,
                "join/slot_manager.html",
                {"join_tournament": self.tournament, "slot_manager_url": slot_manager_url()},
            )
        if self.link.enlists_referee and self.existing_referee is not None:
            messages.info(request, f"You are already a referee in {self.tournament.name}.")
            return self._my_matches()
        pending = self.pending_request
        if pending is not None:
            return render(
                request,
                "join/requested.html",
                {"join_tournament": self.tournament, "link": pending.join_link},
            )
        return super().dispatch(request, *args, **kwargs)

    def _is_limited(self, *, increment):
        return is_ratelimited(
            self.request,
            group=_RATELIMIT_GROUP,
            key=client_ip,
            rate=MISS_RATE,
            increment=increment,
        )

    def _limited(self):
        return render(self.request, "join/invalid.html", {"rate_limited": True}, status=429)

    @cached_property
    def link(self) -> JoinLink | None:
        code = normalize_join_code(self.kwargs["code"])
        if code is None:
            return None
        # A tournament whose people come from the slot manager answers every code of its links
        # with a notice, whatever the link's own switches say: they are only read, never changed.
        works = Q(active=True) | Q(tournament__people_source=Tournament.PeopleSource.SLOT_MANAGER)
        return (
            JoinLink.objects.filter(works, code=code, tournament__is_archived=False)
            .select_related("tournament")
            .first()
        )

    @cached_property
    def tournament(self) -> Tournament | None:
        return self.link.tournament if self.link else None

    @cached_property
    def existing_referee(self) -> Referee | None:
        return self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()

    @cached_property
    def pending_request(self) -> Person | None:
        """The caller's waiting application here, if any."""
        return (
            self.tournament.people.filter(user=self.request.user, status__in=WAITING)
            .select_related("join_link")
            .first()
        )

    @cached_property
    def own_person(self) -> Person | None:
        """The caller's record here, if any (one an organizer added by hand counts, found by
        e-mail): the form starts from their stored answers."""
        return applicant_person(self.tournament, self.request.user)

    def _my_matches(self):
        return redirect("tournament:my_matches", slug=self.tournament.slug)

    def get_initial(self):
        user, person = self.request.user, self.own_person
        initial = ApplicationForm.start_values(self.tournament, user, person)
        if person is None:
            # Someone new here ticks the two boxes as they did at their last tournament.
            return {**initial, **earlier_answers(user, self.tournament)}
        # An empty dietary section is stored as a clearing, so the form starts from the answers.
        # The Cvent boxes start as stored, so an untouched box keeps its answer: an accepted
        # volunteer's unticked box is saved as no.
        stored = (*DIETARY_FIELDS, *REGISTRATION_FIELDS)
        return {**initial, **{name: getattr(person, name) for name in stored}}

    def get_form_kwargs(self):
        # A link for Rescue or OnStage volunteers asks no "Can referee".
        kwargs = {**super().get_form_kwargs(), "tournament": self.tournament}
        return {**kwargs, "join_link": self.link, "person": self.own_person}

    def get_context_data(self, **kwargs):
        # Not ``tournament``: that key draws the sidebar's tournament section, whose nav
        # counts only /t/<slug>/ pages fill, and a join code may open a private tournament.
        return super().get_context_data(
            join_tournament=self.tournament,
            link=self.link,
            link_roles=link_role_labels(self.link),
            **kwargs,
        )

    def form_valid(self, form):
        user, link, tournament = self.request.user, self.link, self.tournament
        try:
            sent = submit_application(tournament, user, form, link)
        except Rejected as exc:
            messages.error(self.request, str(exc))
            return redirect("core:join_code", code=link.code)
        except TournamentArchived:
            return render(self.request, "join/invalid.html", status=404)
        except IntegrityError:
            # A double submit: the first POST already linked this account. Any other clash
            # rolled the join back, so my-matches would 404 on a private tournament.
            if (
                link.enlists_referee
                and tournament.referees.filter(
                    person__user=user, person__status=Person.Status.APPROVED
                ).exists()
            ):
                return self._my_matches()
            raise
        if sent.state is State.STALE:
            return self.render_to_response(self.get_context_data(form=form), status=409)
        # Whichever way they joined: days kept as they were are said once.
        warn_kept_days(self.request, sent.days_kept)
        if sent.state is State.JOINED:
            if link.gives_referee:
                messages.success(self.request, f"You joined {tournament.name} as a referee.")
                return self._my_matches()
            text = f"You joined {tournament.name} as a volunteer."
            if sent.offer_waits:
                text += " Your offer to referee waits for the organizers."
            messages.success(self.request, text)
            return redirect("tournament:dashboard", slug=tournament.slug)
        if sent.state is State.UPDATED:
            messages.info(
                self.request,
                f"You are already a volunteer at {tournament.name}. Your details were updated.",
            )
            return redirect("tournament:dashboard", slug=tournament.slug)
        if sent.state is State.SENT:
            messages.success(
                self.request, "Request sent. You will get an email once it is decided."
            )
        return redirect("core:join_code", code=link.code)  # it says that the application waits


def warn_kept_days(request, kept) -> None:
    """Say which days an approved referee's application left as they were (``kept``: the
    ``days_kept`` of the ``Submission``; nothing when empty)."""
    if kept:
        messages.warning(
            request,
            "These days were left as they were: " + "; ".join(kept) + ". "
            "Ask the organizers to change them.",
        )


class JoinLinkActionView(
    TournamentLockedPostMixin, PostActions, CapabilityRequiredMixin, NoJoinLinksMixin, View
):
    """POST ``action=create|save|recreate|delete``: hosts manage the tournament's join links.

    ``create`` and ``save`` post :class:`core.forms.join.JoinLinkForm`; ``create`` with
    ``then=edit`` opens the new link's page. ``recreate`` gives a link a new code (the old link
    and QR code stop working) and turns it on. ``delete`` removes it (people who joined through
    it keep their roles; a default link is not made again,
    :func:`core.people.join_links.forget_default`) and goes back to the Join links page.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    @cached_property
    def link(self) -> JoinLink:
        return get_object_or_404(self.tournament.join_links, pk=self.kwargs.get("pk"))

    def _back(self, request):
        # The Join links page and the setup wizard send ``next`` to come back to.
        return redirect(safe_next_url(request) or self.url("tournament:join_links"))

    def _save(self, request, link=None):
        """Save the posted form: a new link, or ``link``."""
        form = JoinLinkForm(
            request.POST, instance=link, tournament=self.tournament, actor=request.user
        )
        if form.is_valid():
            saved = form.save()
            done = "saved" if link else "created"
            messages.success(request, f"Join link {saved.label!r} {done}.")
            if link is None and request.POST.get("then") == "edit":
                return redirect(self.url("tournament:join_link_edit", pk=saved.pk))
        elif form.stale:
            latest_url = self.url("tournament:join_link_edit", pk=link.pk)
            return render(
                request,
                "crud/conflict.html",
                {"form": form, "latest_url": latest_url},
                status=409,
            )
        else:
            messages.error(request, form.errors["label"][0])
        return self._back(request)

    def do_create(self, request):
        return self._save(request)

    def do_save(self, request):
        return self._save(request, self.link)

    def do_recreate(self, request):
        self.link.recreate()
        messages.success(
            request,
            f"{self.link.label!r} has a new code and is on. The old link and QR code stop working.",
        )
        return self._back(request)

    def do_delete(self, request):
        forget_default(self.link, request.user)
        self.link.delete()
        messages.success(
            request, f"Join link {self.link.label!r} deleted. People who joined keep their roles."
        )
        return self._back(request)

"""Referee self-join: ``/join/<code>/`` signs the caller up.

A valid code is a credential, so only failed lookups count against the caller's IP:
a crowd of referees on the event's shared network never throttles itself, but guessing does.
"""

from functools import cached_property, lru_cache

import segno
from django import forms
from django.contrib import messages
from django.db import IntegrityError, transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils.safestring import SafeString, mark_safe
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy
from django.views.generic import View
from django.views.generic.edit import FormView
from django_ratelimit.core import is_ratelimited

from core.archive import TournamentArchived, lock_tournament
from core.forms.dietary import DIETARY_FIELDS
from core.forms.join import SUPPORT_FIELDS, TRAVEL_FIELDS, JoinLinkForm, VolunteerForm
from core.forms.qualification_fields import initial_values
from core.forms.travel import TRAVEL_TIMES
from core.i18n import content
from core.mail.volunteer_texts import received_mail, send_now
from core.mixins import CapabilityRequiredMixin
from core.models import (
    JoinLink,
    PendingToast,
    Tournament,
    TournamentMembership,
    normalize_join_code,
)
from core.people.applications import UNDECIDED, applicant_person, record_application
from core.people.approval import Rejected
from core.people.consent import earlier_answers, record_answers
from core.people.default_roles import (
    HOST_ADDED,
    RoleTick,
    chosen_roles,
    in_role_order,
    is_committee,
    role_ticks,
)
from core.people.join_links import forget_default
from core.people.models import Person
from core.people.names import shown_role_label
from core.people.profile import application_start, keep_answers, profile_with_names
from core.people.service import REFEREE_SUMMARY, assignable_roles, referee_role
from core.people.slot_manager import NoJoinLinksMixin, slot_manager_url
from core.ratelimit import client_ip
from core.roles import ROLES, Cap, Sport
from core.views.apply_confirm import form_url, hold_for_confirmation
from core.views.apply_start import start_page
from core.web.nav import append_next, safe_next_url
from soccer.models import Referee

MISS_RATE = "20/h"
_RATELIMIT_GROUP = "core.join.miss"


def draw_qr_svg(url, *, title) -> SafeString:
    """An inline SVG QR code for ``url``, styled by ``.join-qr-svg``.

    ``title`` is its accessible name; a page can show more than one code, so say
    which link it is.
    """
    qr = segno.make(url, error="m")
    # Safe: segno emits only path data for the modules plus the title, which it escapes.
    svg = qr.svg_inline(
        scale=4, border=4, light="#fff", omitsize=True, svgclass="join-qr-svg", title=title
    )
    return mark_safe(svg)


#: Cached: a public tournament page draws the same code on every view. A link that is shown once
#: or holds a secret takes ``draw_qr_svg``.
qr_svg = lru_cache(maxsize=128)(draw_qr_svg)


def link_role_labels(link) -> list[str]:
    """The labels of the roles ``link`` names, in role order. A link that approves at once never
    gives a committee role (``approve_without_decider``), so it does not name one either."""
    roles, tournament = link.roles.all(), link.tournament
    if link.approves_at_once:
        roles = [role for role in roles if not is_committee(role)]
    return [shown_role_label(role, tournament) for role in in_role_order(roles)]


def join_link_context(request, link) -> dict:
    """Template context for one join link: its URL, QR code, code and preset roles."""
    url = request.build_absolute_uri(reverse("core:join_code", args=[link.code]))
    title = _("QR code for the join link %(name)s") % {"name": content.shown(link, "label")}
    return {
        "link": link,
        "url": url,
        "entry_url": request.build_absolute_uri(f"{reverse('core:volunteer_list')}#join"),
        "code": link.code,
        "qr_svg": qr_svg(url, title=title),
        "roles": link_role_labels(link),
    }


def join_links(request, tournament) -> list[dict]:
    """Every join link of the tournament, on or off, as template contexts."""
    links = tournament.join_links.prefetch_related("roles")
    return [join_link_context(request, link) for link in links]


def stored_answers(person) -> dict:
    """The answers ``person``'s application form starts from, empty ones left out: sent empty,
    they clear what is stored (``CLEARED_WHEN_EMPTY``). The team and the Cvent boxes too: an
    accepted volunteer's unticked box is saved as no."""
    names = (
        *DIETARY_FIELDS,
        *SUPPORT_FIELDS,
        "symposium_attending",
        "about",
        "motivation",
        *TRAVEL_FIELDS,
        *TRAVEL_TIMES,
        "region",
        "past_tournaments",
    )
    answers = {name: getattr(person, name) for name in names}
    return {name: value for name, value in answers.items() if value not in (None, "", [])}


class JoinCodeForm(forms.Form):
    code = forms.CharField(
        label=gettext_lazy("Join code"),
        max_length=20,
        help_text=gettext_lazy("The 8-character code your organizer shared, e.g. 7KQ2M9XA."),
        widget=forms.TextInput(
            attrs={"autocomplete": "off", "autocapitalize": "characters", "spellcheck": "false"}
        ),
    )

    def clean_code(self):
        code = normalize_join_code(self.cleaned_data["code"])
        if code is None:
            raise forms.ValidationError(_("A join code is 8 letters and digits."))
        return code


class JoinCodeEntryView(View):
    """``/join/``, the code's old page: ``/volunteer/`` takes the code now, also as ``?code=…``."""

    def get(self, request, *args, **kwargs):
        query = f"?{request.GET.urlencode()}" if request.GET else ""
        return redirect(f"{reverse('core:volunteer_list')}{query}#join")


class JoinView(FormView):
    """``/join/<code>/``: a join link opens the volunteer form with its preset roles. Signing up
    sends a request, unless the link auto-approves.

    The request is decided like any volunteer request: hosts, committees and (if the tournament
    allows it) other volunteers and referees, each limited to the roles they may give. A link
    marked auto-approve skips that: the caller gets the preset roles now (and becomes a referee
    if the link enlists referees). A signed-out caller fills the same form in, and it is sent
    once they confirm their e-mail (``core.views.apply_confirm``).
    """

    template_name = "join/form.html"
    form_class = VolunteerForm
    #: Days an approved referee's application left as they were (``record_application``).
    availability_kept: list = []

    def dispatch(self, request, *args, **kwargs):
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
            messages.info(
                request,
                _("You are already a referee in %(tournament)s.")
                % {"tournament": self.tournament.name},
            )
            return self._my_matches()
        pending = self.pending_request
        if pending is not None:
            return render(
                request,
                "join/requested.html",
                {
                    "join_tournament": self.tournament,
                    "link": pending.join_link,
                    "waitlisted": pending.status == Person.Status.WAITLISTED,
                },
            )
        if request.method == "GET" and not request.user.is_authenticated:
            # A link that accepts at once gives roles to an account, so it needs one.
            if self.link.approves_at_once or "guest" not in request.GET:
                return start_page(request, self.tournament, join_link=self.link)
        elif request.method == "GET" and self.own_person is None and not self.profile:
            here = form_url(self.tournament, self.link)
            return redirect(append_next(reverse("core:profile"), here))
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
        if not self.request.user.is_authenticated:
            return None
        return self.tournament.referees.filter(
            person__user=self.request.user, person__status=Person.Status.APPROVED
        ).first()

    @cached_property
    def pending_request(self) -> Person | None:
        """The caller's waiting application here, if any."""
        if not self.request.user.is_authenticated:
            return None
        return (
            self.tournament.people.filter(user=self.request.user, status__in=UNDECIDED)
            .select_related("join_link")
            .first()
        )

    @cached_property
    def own_person(self) -> Person | None:
        """The caller's record here, if any (one an organizer added by hand counts, found by
        e-mail): the form starts from their stored answers."""
        if not self.request.user.is_authenticated:
            return None
        return applicant_person(self.tournament, self.request.user)

    @cached_property
    def profile(self) -> dict:
        """The answers of the caller's profile, which a new application starts with."""
        return application_start(self.request.user, self.tournament)

    def _my_matches(self):
        return redirect("tournament:my_matches", slug=self.tournament.slug)

    def get_initial(self):
        # The custom qualification values of the person this application updates, so an
        # untouched yes/no box posts back as it is stored instead of clearing it.
        user, person = self.request.user, self.own_person
        if not user.is_authenticated:
            return {"token": VolunteerForm.application_token(self.tournament, None)}
        initial = {
            "first_name": user.first_name,
            "last_name": user.last_name,
            "token": VolunteerForm.application_token(self.tournament, person),
            **(initial_values(person) if person else {}),
        }
        if person is None:
            # Someone new here starts from their profile, and ticks the two boxes as they did at
            # their last tournament.
            initial.update(self.profile, **earlier_answers(user, self.tournament))
        else:
            initial.update(stored_answers(person))
        return initial

    def get_form_kwargs(self):
        # A link for Rescue or OnStage volunteers asks no "Can referee" (VA-04).
        kwargs = {**super().get_form_kwargs(), "tournament": self.tournament}
        signed_out = not self.request.user.is_authenticated
        return {
            **kwargs,
            "join_link": self.link,
            "person": self.own_person,
            "signed_out": signed_out,
            "profile": None
            if self.own_person
            else profile_with_names(self.request.user, self.profile),
        }

    def get_context_data(self, **kwargs):
        # Not ``tournament``: that key draws the sidebar's tournament section, whose nav
        # counts only /t/<slug>/ pages fill, and a join code may open a private tournament.
        return super().get_context_data(
            join_tournament=self.tournament,
            link=self.link,
            link_roles=link_role_labels(self.link),
            from_profile=self.own_person is None and bool(self.profile),
            starts_profile=self.own_person is None and not self.profile,
            **kwargs,
        )

    def form_valid(self, form):
        guest = getattr(self.request, "confirmed_guest", None)  # core.views.apply_confirm
        user, link, tournament = guest or self.request.user, self.link, self.tournament
        data = form.cleaned_data
        can = list(data.get("leagues", []))
        wanted = list(data.get("wanted_leagues", []))
        try:
            if guest is None and not user.is_authenticated:
                held = hold_for_confirmation(self.request, form, tournament, join_link=link)
                return held or self.form_invalid(form)
            with transaction.atomic():
                # Re-checks the archive on the locked row: a tournament archived since the
                # code was looked up takes no new referees.
                lock_tournament(tournament.pk)
                if (person := applicant_person(tournament, user)) and person.status in UNDECIDED:
                    # An application waits (a double submit, or one sent since the page checked):
                    # it stays with its deciders, and not even an auto-approve link accepts it.
                    # The page says it is waiting.
                    return redirect("core:join_code", code=link.code)
                if not form.check_application(tournament, user):
                    return self.render_to_response(self.get_context_data(form=form), status=409)
                if link.approves_at_once:
                    referee = self._join_at_once(form, can, wanted)
                    notify_hosts(
                        tournament,
                        f"{data['first_name']} {data['last_name']} joined {tournament.name} "
                        + ("as a referee." if referee else "as a volunteer."),  # not translated
                        exclude=user,
                    )
                else:
                    applicant = self._ask(form, can, wanted)
                    if applicant.status == Person.Status.APPROVED:
                        # Already a volunteer: nothing waits, so the link's sports apply now;
                        # its roles do not (organizers give roles).
                        applicant.set_disciplines(
                            [*applicant.discipline_list, *link.join_disciplines]
                        )
                        applicant.save(update_fields=["league_type", "disciplines"])
                    else:
                        notify_hosts(
                            tournament,
                            f"{applicant.full_name} asked to join {tournament.name} "
                            f"through the link {link.label!r}.",  # not translated
                            exclude=None if guest else user,
                        )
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
        # Whichever way they joined: days kept as they were are said once.
        warn_kept_days(self.request, self.availability_kept)
        if link.approves_at_once:
            if link.gives_referee:
                text = _("You joined %(tournament)s as a referee.")
                messages.success(self.request, text % {"tournament": tournament.name})
                return self._my_matches()
            if self._offers(can, wanted):
                text = _(
                    "You joined %(tournament)s as a volunteer. Your offer to referee waits for "
                    "the organizers."
                )
            else:
                text = _("You joined %(tournament)s as a volunteer.")
            messages.success(self.request, text % {"tournament": tournament.name})
            return redirect("tournament:dashboard", slug=tournament.slug)
        if applicant.status == Person.Status.APPROVED:
            messages.info(
                self.request,
                _("You are already a volunteer at %(tournament)s. Your details were updated.")
                % {"tournament": tournament.name},
            )
            return redirect("tournament:dashboard", slug=tournament.slug)
        send_now(received_mail(applicant))
        if guest is not None:
            return redirect("core:apply_done")
        messages.success(self.request, _("Request sent. You will get an email once it is decided."))
        return redirect("core:join_code", code=link.code)

    def _ask(self, form, can, wanted) -> Person:
        """The application a person who joined through a link leaves for the approvers: their
        wishes, then the wanted leagues ranked before the ones they only can referee."""
        guest = getattr(self.request, "confirmed_guest", None)
        person = record_application(
            self.tournament,
            guest or self.request.user,
            first_name=form.cleaned_data["first_name"],
            last_name=form.cleaned_data["last_name"],
            wishes=form.wishes(),
            leagues=[*wanted, *(league for league in can if league not in wanted)],
            referee=self.link.enlists_referee,
            join_link=self.link,
            details=form.details(),
            review_counts=form.review_counts(),
            referee_answers=form.referee_answers(),
            availability=form.availability_picks(),
            qualifications=form.qualification_values(),
            preference=form.preference(),
        )
        record_answers(person, **form.consent_answers())
        if self.own_person is None and guest is None:
            keep_answers(self.request.user, form.cleaned_data, day=self.tournament.start_date)
        self.availability_kept = getattr(person, "availability_kept", [])
        return person

    def _offers(self, can, wanted) -> bool:
        """At once through a link without the referee role, they picked leagues to referee: an
        offer that waits for a decider (Ruling AT)."""
        link = self.link
        return link.enlists_referee and not link.gives_referee and bool(can or wanted)

    def _join_at_once(self, form, can, wanted) -> Referee | None:
        """Auto-approve: volunteer and preset roles, with no approver; a referee only when the
        link names the referee role (Ruling AT)."""
        # Imported here: volunteer_form imports this module.
        from core.views.volunteer_form import approve_without_decider

        link = self.link
        person = approve_without_decider(
            self.request,
            link,
            form.cleaned_data["first_name"],
            form.cleaned_data["last_name"],
            can,
            wanted,
            referee=link.gives_referee,
            offer=self._offers(can, wanted),
            details=form.details(),
            review_counts=form.review_counts(),
            referee_answers=form.referee_answers(),
            availability=form.availability_picks(),
            qualifications=form.qualification_values(),
        )
        record_answers(person, **form.consent_answers())
        if self.own_person is None:
            keep_answers(self.request.user, form.cleaned_data, day=self.tournament.start_date)
        self.availability_kept = getattr(person, "availability_kept", [])
        return person.referee if link.gives_referee else None


def warn_kept_days(request, kept) -> None:
    """Say which days an approved referee's application left as they were (``kept``: the
    ``availability_kept`` of ``record_application``'s person; nothing when empty)."""
    if kept:
        messages.warning(
            request,
            _("These days were left as they were: %(days)s. Ask the organizers to change them.")
            % {"days": "; ".join(kept)},
        )


def notify_hosts(tournament, text, *, exclude) -> None:
    """Toast ``text`` to the tournament's active hosts, except the ``exclude`` user."""
    hosts = tournament.memberships.filter(
        role=TournamentMembership.Role.HOST, user__is_active=True
    ).exclude(user=exclude)
    PendingToast.objects.bulk_create(
        PendingToast(recipient_id=user_id, level=PendingToast.Level.INFO, text=text)
        for user_id in hosts.values_list("user_id", flat=True)
    )


class JoinLinkActionView(CapabilityRequiredMixin, NoJoinLinksMixin, View):
    """POST ``action=create|save|deactivate|recreate|disable|enable|delete``: hosts manage the
    tournament's join links.

    ``create`` and ``save`` take a ``label``, the ticked ``roles``, ``auto_approve`` and (when the
    form shows it, ``active_shown``) ``active``; the roles are clamped like any role tick list
    (never host). ``create`` with ``then=edit`` opens the new link's page. ``recreate`` gives a
    link a new code (the old link and QR code stop working) and turns it on; ``deactivate`` ends
    a link for good (the code is kept) until ``recreate``. ``delete`` removes it (people who
    joined through it keep their roles; a default link is not made again,
    :func:`core.people.join_links.forget_default`) and goes back to the Join links page.
    """

    required_caps = Cap.TOURNAMENT_SETTINGS
    http_method_names = ["post"]

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            # Under the row lock, so an archive that committed since dispatch refuses.
            self.tournament = lock_tournament(self.tournament.pk)
            return self._apply(request)

    def _back(self, request):
        # The Join links page and the setup wizard send ``next`` to come back to.
        return redirect(
            safe_next_url(request)
            or reverse("tournament:join_links", kwargs={"slug": self.tournament.slug})
        )

    def _fields(self, request) -> dict | None:
        label = (request.POST.get("label") or "").strip()[:100]
        if not label:
            messages.error(request, "Give the join link a label, e.g. Referees.")
            return None
        fields = {"label": label, "auto_approve": request.POST.get("auto_approve") == "on"}
        if "active_shown" in request.POST:
            fields["active"] = request.POST.get("active") == "on"
        # A post that carried no tick list (a stale form, a script) leaves the roles as they are.
        # A link never gives a committee role, so its form offers none. The referee role has no
        # permission set: it is ticked as ``REFEREE_TICK``, for whoever may give it.
        if "roles_shown" in request.POST or "roles" in request.POST:
            posted = request.POST.getlist("roles")
            chosen = chosen_roles(posted, self.tournament, request.user)
            roles = [role for role in chosen if not is_committee(role)]
            referee = _giveable_referee_role(self.tournament, request.user)
            if REFEREE_TICK in posted and referee is not None:
                roles.append(referee)
            fields["roles"] = roles
        return fields

    def _conflict(self, request, form, page, *args):
        """The refused draft, with a link to ``page`` as it is now."""
        latest_url = reverse(f"tournament:{page}", args=[self.tournament.slug, *args])
        context = {"form": form, "latest_url": latest_url}
        return render(request, "crud/conflict.html", context, status=409)

    def _translations_refused(self, request, form) -> bool:
        """Say what is wrong with the posted translations, if anything."""
        errors = form.translation_errors()
        if errors:
            messages.error(request, " ".join(errors))
        return bool(errors)

    def _apply(self, request):
        tournament = self.tournament
        action = request.POST.get("action")
        if "pk" not in self.kwargs:  # the collection URL only creates
            if action == "create":
                fields = self._fields(request)
                if fields is not None:
                    new = JoinLink(tournament=tournament, label=fields["label"])
                    form = JoinLinkForm(
                        request.POST,
                        instance=new,
                        role_groups=link_role_groups(tournament, request.user),
                    )
                    if form.stale:
                        return self._conflict(request, form, "join_link_new")
                    if self._translations_refused(request, form):
                        return self._back(request)
                    fields["translations"] = form.merged_translations()
                    link = JoinLink.create_for(tournament, created_by=request.user, **fields)
                    messages.success(request, f"Join link {link.label!r} created.")
                    if request.POST.get("then") == "edit":
                        return redirect(
                            "tournament:join_link_edit", slug=tournament.slug, pk=link.pk
                        )
            return self._back(request)
        link = get_object_or_404(tournament.join_links, pk=self.kwargs["pk"])
        if action == "save":
            form = JoinLinkForm(
                request.POST,
                instance=link,
                role_groups=link_role_groups(tournament, request.user, link),
            )
            if form.stale:
                return self._conflict(request, form, "join_link_edit", link.pk)
            fields = self._fields(request)
            if fields is not None and not self._translations_refused(request, form):
                roles = fields.pop("roles", None)
                if link.is_revoked:
                    fields.pop("active", None)  # only a new code turns it on again
                for key, value in fields.items():
                    setattr(link, key, value)
                link.translations = form.merged_translations()
                link.save(update_fields=[*fields, "translations"])
                if roles is not None:
                    # The tick list shows the permission roles and the referee role; a custom
                    # role stays.
                    kept = link.roles.filter(permission="", is_referee=False)
                    link.roles.set([*kept, *roles])
                messages.success(request, f"Join link {link.label!r} saved.")
        elif action == "deactivate" and not link.is_revoked:
            link.deactivate()
            messages.success(
                request,
                f"The link and QR code of {link.label!r} stop working for good. People who "
                "already joined keep their roles.",
            )
        elif action == "recreate":
            link.recreate()
            messages.success(
                request,
                f"{link.label!r} has a new code and is on. The old link and QR code stop working.",
            )
        elif action == "delete":
            label = link.label
            forget_default(link, request.user)
            link.delete()
            messages.success(
                request, f"Join link {label!r} deleted. People who joined keep their roles."
            )
        elif action == "disable" and link.active:
            link.active = False
            link.save(update_fields=["active"])
            messages.success(
                request, f"Join link {link.label!r} turned off. Its link and QR code stop working."
            )
        elif action == "enable" and not link.active and not link.is_revoked:
            link.active = True
            link.save(update_fields=["active"])
            messages.success(request, f"Join link {link.label!r} turned on.")
        return self._back(request)


#: The value of the join link grid's tick for the referee role.
REFEREE_TICK = "referee"


def _giveable_referee_role(tournament, actor):
    """The tournament's referee role if ``actor`` may give it, else None."""
    role = referee_role(tournament)
    return role if assignable_roles(actor, tournament).filter(pk=role.pk).exists() else None


def link_role_groups(tournament, actor, link=None) -> list[tuple[str, list]]:
    """The tick list of a join link form as ``(sport label, [(column label, tick)])`` grid
    groups: the link's roles, or the tournament default, never a committee role (a link never
    gives one). The sport heads its columns: "Rescue: Robot inspector" is "Robot inspector",
    "Soccer: Referee" is "Referee". The referee role closes the soccer group (it has no
    permission set, so no key of its own)."""
    ticked = None if link is None else [role.permission for role in link.roles.all()]
    groups: dict[str, list] = {}
    for tick in role_ticks(tournament, actor, ticked=ticked, added_by=HOST_ADDED):
        role = ROLES[tick.key]
        if not role.committee:
            sport = role.sport.label
            groups.setdefault(sport, []).append((tick.label.removeprefix(f"{sport}: "), tick))
    referee = _giveable_referee_role(tournament, actor)
    if referee is not None:
        tick = RoleTick(
            key=REFEREE_TICK,
            label=referee.name,
            summary=REFEREE_SUMMARY,
            checked=link is not None and any(r.is_referee for r in link.roles.all()),
            disabled=False,
        )
        sport = Sport.SOCCER.label
        groups.setdefault(sport, []).append((referee.name.removeprefix(f"{sport}: "), tick))
    return list(groups.items())

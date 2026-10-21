"""Reservation / slot booking: host-configured bookable time slots targeted
at leagues/teams, with a team-facing self-service booking flow.

Source CMS surface: ``models/reservation.js`` (schema), ``routes/api/
reservation.js`` (admin CRUD at lines 79-331, public booking flow at lines
333-600). Migration plan Phase 4/5, "Reservation / slot booking" slice.
Structurally mirrors ``rescue/surveys.py`` for the host list-then-builder
shape and the ``TeamPortalMixin``-based team-facing view, but the domain
itself (a small number of shared, capacity-limited time slots, not one row
per team) is closer to a lightweight scheduling problem than a form.

Two deliberate behaviour differences from the source, both migration-plan
decisions:

* **No "both targets empty = everyone" fallback** (contrast
  ``rescue.surveys.Survey.targets_team``, which treats that as
  tournament-wide). The source's own ``$or: [{league: team.league}, {team:
  teamId}]`` query (``routes/api/reservation.js`` lines 360-363, 429-432)
  matches nothing when both arrays are empty even though the reservation
  is ``enable: true`` -- for Reservation this migration keeps that literal
  (if surprising) semantics rather than "fixing" it: an untargeted
  reservation is a host configuration mistake (leagues/teams not picked
  yet), and treating it as instantly visible to every team the moment
  ``enabled`` flips true is the more dangerous default for a
  *capacity-limited* booking flow (Survey's "everyone can answer"
  fallback has no such downside -- answering isn't a scarce resource).
* **Real overbooking-race fix**: the source reads the whole reservation
  document, checks ``max - booked.length`` in Node, then calls ``.save()``
  (``routes/api/reservation.js`` lines 451-472) -- two concurrent booking
  requests can both read "1 spot available" before either write lands,
  over-booking the slot (a classic Mongoose read-modify-write race; the
  source's Socket.IO ``update`` emit -- skipped entirely in this
  migration, no realtime infra here -- does not fix this, it only tells
  other *open tabs* to refetch after the fact). ``book_slot()`` below uses
  a real ``select_for_update()`` row lock instead; see its docstring.

Skips the source's ``i18n``/``languages`` arrays, same single-language
simplification as every other Rescue feature in this migration.
"""

from datetime import timedelta

from django import forms
from django.contrib import messages
from django.db import IntegrityError, models, transaction
from django.db.models import Count
from django.http import Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import TemplateView, View

from core.models import League, Team
from core.roles import Cap
from core.scopes import can
from rescue.portal import TeamPortalMixin, TeamServicesRequiredMixin

# ---------------------------------------------------------------------------
# Models
# ---------------------------------------------------------------------------


class RescueReservation(models.Model):
    """One bookable-slot campaign, targeted at some subset of a
    tournament's leagues/teams (source: ``models/reservation.js``).
    Tournament-scoped rather than league- or stage-scoped: the source
    scopes by ``competition`` + ``league[]`` + ``team[]``, never by
    round/stage, so a single reservation can span every Rescue league in
    the tournament (e.g. a shared "interview slot" booking)."""

    tournament = models.ForeignKey(
        "core.Tournament", on_delete=models.CASCADE, related_name="reservations"
    )
    leagues = models.ManyToManyField(
        "core.League", blank=True, related_name="targeted_reservations"
    )
    teams = models.ManyToManyField("core.Team", blank=True, related_name="targeted_reservations")
    name = models.CharField(max_length=200)
    description = models.TextField(blank=True, default="")
    deadline = models.DateTimeField()
    enabled = models.BooleanField(default=False)

    def __str__(self):
        return self.name

    def deadline_passed(self, *, at=None):
        return self.deadline < (at or timezone.now())

    def targets_team(self, team):
        """A team is targeted only if its league is in ``leagues`` OR it
        is listed directly in ``teams`` -- literally mirrors the source's
        ``$or: [{league: team.league}, {team: teamId}]``
        (``routes/api/reservation.js`` lines 360-363). Deliberately NOT
        "both empty means everyone" (contrast
        ``rescue.surveys.Survey.targets_team``) -- see this class's
        docstring for why that fix does not apply here."""
        return (
            self.leagues.filter(pk=team.league_id).exists()
            or self.teams.filter(pk=team.pk).exists()
        )


class RescueReservationSlot(models.Model):
    """One bookable time slot within a reservation (source:
    ``reservation.slot[]`` subdocument, ``models/reservation.js`` lines
    26-32). The source's synthetic ``slotId`` string is dropped -- Django's
    integer pk already uniquely (and simply) identifies a slot; the source
    only needed a hand-rolled id because Mongoose subdocuments don't
    expose their ObjectId to the Angular frontend as directly."""

    reservation = models.ForeignKey(
        RescueReservation, on_delete=models.CASCADE, related_name="slots"
    )
    start = models.DateTimeField()
    duration_minutes = models.PositiveIntegerField(default=15)
    capacity = models.PositiveIntegerField(default=1)

    class Meta:
        ordering = ["start"]

    def __str__(self):
        return f"{self.reservation.name} @ {self.start:%Y-%m-%d %H:%M}"

    def available_capacity(self):
        """Not used on the hot GET-render path (views annotate
        ``booked_count`` via ``Count("bookings")`` across a whole slot
        grid to avoid N+1); this is for ``book_slot()``'s single-slot
        check and for tests."""
        return max(self.capacity - self.bookings.count(), 0)


class RescueReservationBooking(models.Model):
    """One team's booking of one slot. ``reservation`` is denormalized
    from ``slot.reservation`` purely so the database can enforce "one
    booking per team per *reservation*" (not per-slot -- source:
    ``routes/api/reservation.js`` lines 443-449, a team already holding
    *any* slot in this reservation is rejected, error 'It is not allowed
    to book more than one slot.') with a single ``UniqueConstraint``. A
    constraint on ``(slot, team)`` alone would only stop a team
    double-booking the *same* slot, not a different one in the same
    reservation."""

    slot = models.ForeignKey(
        RescueReservationSlot, on_delete=models.CASCADE, related_name="bookings"
    )
    reservation = models.ForeignKey(
        RescueReservation, on_delete=models.CASCADE, related_name="bookings"
    )
    team = models.ForeignKey(
        "core.Team", on_delete=models.CASCADE, related_name="reservation_bookings"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["reservation", "team"], name="reservationbooking_one_per_team"
            ),
        ]
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.team} @ {self.slot}"

    def save(self, *args, **kwargs):
        # Always derive from the slot rather than trusting a caller-
        # supplied value, so the denormalized column can never drift out
        # of sync with the slot it actually belongs to.
        self.reservation_id = self.slot.reservation_id
        super().save(*args, **kwargs)


class ReservationError(Exception):
    """User-facing booking failure: slot full, or team already holds a
    booking elsewhere in this reservation. Callers show ``str(exc)`` to
    the team (mirrors the source's ``res.status(400).send({msg: ...})``
    messages, see ``book_slot()``)."""


def book_slot(slot, team):
    """Book ``team`` into ``slot``, race-safe under concurrent requests.

    The source (``routes/api/reservation.js`` lines 443-482) reads the
    whole reservation document, checks capacity in Node, then calls
    ``.save()`` -- two concurrent requests can both pass the capacity
    check before either write lands, over-booking the slot (a classic
    Mongoose read-modify-write race). Postgres gives us a real fix:
    ``select_for_update()`` takes a row lock on the slot for the duration
    of this transaction, so a second concurrent booker blocks until the
    first commits (or rolls back), then re-evaluates capacity against the
    now-current booking count -- no two requests can ever both see "1
    spot left" and both proceed. The one-booking-per-team rule is
    additionally guarded by a DB-level ``UniqueConstraint`` (reservation,
    team) on ``RescueReservationBooking``, which is race-safe by
    construction even without the lock (a losing concurrent insert raises
    ``IntegrityError``, caught below).
    """
    with transaction.atomic():
        locked_slot = (
            RescueReservationSlot.objects.select_for_update()
            .select_related("reservation")
            .get(pk=slot.pk)
        )
        reservation = locked_slot.reservation
        if RescueReservationBooking.objects.filter(reservation=reservation, team=team).exists():
            raise ReservationError("Your team has already booked a slot for this reservation.")
        if locked_slot.available_capacity() <= 0:
            raise ReservationError(
                "It looks like another team just booked this slot. Please choose another one."
            )
        try:
            return RescueReservationBooking.objects.create(
                slot=locked_slot, reservation=reservation, team=team
            )
        except IntegrityError as exc:
            raise ReservationError(
                "Your team has already booked a slot for this reservation."
            ) from exc


# ---------------------------------------------------------------------------
# Forms
#
# Self-contained in this module (not the shared rescue/forms.py that
# Document/Survey/Map/Round/Field forms live in) -- per this migration
# wave's isolation rules, every feature file owns its own model/view/form
# classes so parallel agents never collide on one shared forms module.
# ---------------------------------------------------------------------------


class RescueReservationCreateForm(forms.ModelForm):
    """Name a brand-new reservation. Creation is deliberately bound to the
    settings editor (mirrors ``RescueSurveyCreateForm``): this form only
    exists so 'Create a new reservation' can mint a row and redirect
    straight into ``RescueReservationEditView``. ``deadline`` has no model
    default (a required ``DateTimeField``), so this form seeds it with a
    sensible "due in 30 days" placeholder -- the host adjusts it in the
    editor immediately afterwards."""

    class Meta:
        model = RescueReservation
        fields = ["name"]

    def __init__(self, *args, tournament, **kwargs):
        super().__init__(*args, **kwargs)
        self.tournament = tournament

    def save(self, commit=True):
        self.instance.tournament = self.tournament
        self.instance.deadline = timezone.now() + timedelta(days=30)
        return super().save(commit=commit)


class RescueReservationBuilderForm(forms.ModelForm):
    """Host-facing settings + targeting editor for one ``RescueReservation``
    (``RescueReservationEditView`` below). ``leagues``/``teams`` are scoped
    to this tournament's Rescue leagues/teams, same widget choice as
    ``RescueSurveyBuilderForm`` -- but unlike Survey, leaving both empty
    here does NOT target the whole tournament: it makes the reservation
    invisible to everyone (see ``RescueReservation.targets_team``'s
    docstring)."""

    class Meta:
        model = RescueReservation
        fields = ["name", "description", "enabled", "deadline", "leagues", "teams"]
        widgets = {
            "description": forms.Textarea(attrs={"rows": 3}),
            "deadline": forms.DateTimeInput(
                attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"
            ),
        }

    def __init__(self, *args, tournament, **kwargs):
        # Imported lazily: rescue.models imports this module, and
        # rescue.forms imports rescue.models.
        from rescue.forms import localize_datetime_fields

        super().__init__(*args, **kwargs)
        self.tournament = tournament
        localize_datetime_fields(self, tournament, "deadline")
        # Widget must be swapped in BEFORE the queryset assignment below:
        # ModelMultipleChoiceField's `queryset` setter propagates choices
        # onto `self.widget` as it runs, so assigning a new widget
        # afterwards would silently discard them (widget.choices stays
        # empty, rendering an empty checkbox list with no error).
        self.fields["leagues"].widget = forms.CheckboxSelectMultiple()
        self.fields["leagues"].queryset = tournament.leagues.filter(
            league_type=League.Type.RESCUE
        ).order_by("abbrev")
        self.fields["leagues"].required = False
        self.fields["teams"].widget = forms.CheckboxSelectMultiple()
        self.fields["teams"].queryset = Team.objects.filter(
            league__tournament=tournament, league__league_type=League.Type.RESCUE
        ).order_by("league__abbrev", "name")
        self.fields["teams"].required = False

    def save(self, commit=True):
        self.instance.tournament = self.tournament
        return super().save(commit=commit)


class RescueReservationSlotForm(forms.ModelForm):
    """Add/edit one slot within a reservation
    (``RescueReservationSlotsView`` below) -- 3 scalar fields, no
    targeting of its own (a slot inherits its reservation's targeting)."""

    class Meta:
        model = RescueReservationSlot
        fields = ["start", "duration_minutes", "capacity"]
        widgets = {
            "start": forms.DateTimeInput(attrs={"type": "datetime-local"}, format="%Y-%m-%dT%H:%M"),
        }

    def __init__(self, *args, tournament, **kwargs):
        from rescue.forms import localize_datetime_fields

        super().__init__(*args, **kwargs)
        localize_datetime_fields(self, tournament, "start")


# ---------------------------------------------------------------------------
# Host: list + create (creation is bound to the settings editor, no
# standalone "new reservation" form -- mirrors RescueSurveyListView).
# ---------------------------------------------------------------------------


class RescueReservationListView(TeamServicesRequiredMixin, TemplateView):
    """Tournament-scoped (not league-scoped -- a reservation targets
    leagues/teams via M2M, same reasoning as ``RescueSurveyListView``)
    list of reservations, plus a name-only create form that mints a blank
    reservation and redirects straight into the settings editor."""

    template_name = "rescue/reservation_list.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        ctx.update(
            {
                "tournament": self.tournament,
                "reservations": RescueReservation.objects.filter(tournament=self.tournament)
                .annotate(
                    slot_count=Count("slots", distinct=True),
                    booking_count=Count("bookings", distinct=True),
                )
                .order_by("-deadline"),
                "create_form": kwargs.get("create_form")
                or RescueReservationCreateForm(tournament=self.tournament),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        form = RescueReservationCreateForm(request.POST, tournament=self.tournament)
        if form.is_valid():
            reservation = form.save()
            return redirect("rescue:reservation_edit", slug=self.tournament.slug, pk=reservation.pk)
        return self.render_to_response(self.get_context_data(create_form=form), status=400)


# ---------------------------------------------------------------------------
# Host: settings + targeting editor
# ---------------------------------------------------------------------------


class RescueReservationEditView(TeamServicesRequiredMixin, View):
    """See ``RescueReservationBuilderForm``'s docstring for the "both
    targets empty means invisible, not everyone" note."""

    template_name = "rescue/reservation_edit.html"

    def _reservation(self):
        return get_object_or_404(
            RescueReservation, pk=self.kwargs["pk"], tournament=self.tournament
        )

    def get(self, request, *args, **kwargs):
        reservation = self._reservation()
        form = RescueReservationBuilderForm(instance=reservation, tournament=self.tournament)
        return render(request, self.template_name, self._context(reservation, form))

    def post(self, request, *args, **kwargs):
        reservation = self._reservation()
        form = RescueReservationBuilderForm(
            request.POST, instance=reservation, tournament=self.tournament
        )
        if form.is_valid():
            form.save()
            messages.success(request, "Reservation saved.")
            return redirect("rescue:reservation_edit", slug=self.tournament.slug, pk=reservation.pk)
        return render(request, self.template_name, self._context(reservation, form), status=400)

    def _context(self, reservation, form):
        return {"tournament": self.tournament, "reservation": reservation, "form": form}


# ---------------------------------------------------------------------------
# Host: slot CRUD (inline add/edit/delete on one page)
# ---------------------------------------------------------------------------


# The edit row shares the page with the add form, so its inputs need their
# own ids for the "Not saved" summary links to land on the right field.
EDIT_SLOT_AUTO_ID = "id_edit_%s"


class RescueReservationSlotsView(TeamServicesRequiredMixin, TemplateView):
    """Slot list for one reservation with an inline "add slot" form
    (mirrors ``RescueRoundListView``/``RescueFieldListView``'s add-form
    shape) plus in-place row editing: ``?edit_slot=<pk>`` swaps that row
    for an edit form (no page navigation, no JS -- a plain GET query
    param), which POSTs back to this same URL with a hidden ``slot_pk``.
    Deletion is a separate small view (``RescueReservationSlotDeleteView``),
    mirroring ``RescueRoundDeleteView``/``RescueFieldDeleteView``."""

    template_name = "rescue/reservation_slots.html"

    def _reservation(self):
        return get_object_or_404(
            RescueReservation, pk=self.kwargs["pk"], tournament=self.tournament
        )

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        reservation = self._reservation()
        slots = list(reservation.slots.annotate(booked_count=Count("bookings")))
        editing_pk = kwargs.get("editing_pk") or self.request.GET.get("edit_slot")
        editing_slot = (
            next((s for s in slots if str(s.pk) == str(editing_pk)), None) if editing_pk else None
        )
        ctx.update(
            {
                "tournament": self.tournament,
                "reservation": reservation,
                "slots": slots,
                "editing_slot": editing_slot,
                "edit_form": kwargs.get("edit_form")
                or (
                    RescueReservationSlotForm(
                        instance=editing_slot, tournament=self.tournament, auto_id=EDIT_SLOT_AUTO_ID
                    )
                    if editing_slot
                    else None
                ),
                "create_form": kwargs.get("create_form")
                or RescueReservationSlotForm(tournament=self.tournament),
            }
        )
        return ctx

    def post(self, request, *args, **kwargs):
        reservation = self._reservation()

        slot_pk = request.POST.get("slot_pk")
        if slot_pk:
            slot = get_object_or_404(RescueReservationSlot, pk=slot_pk, reservation=reservation)
            form = RescueReservationSlotForm(
                request.POST, instance=slot, tournament=self.tournament, auto_id=EDIT_SLOT_AUTO_ID
            )
            if form.is_valid():
                form.save()
                messages.success(request, "Slot saved.")
                return redirect(
                    "rescue:reservation_slots", slug=self.tournament.slug, pk=reservation.pk
                )
            return self.render_to_response(
                self.get_context_data(edit_form=form, editing_pk=slot_pk), status=400
            )

        form = RescueReservationSlotForm(request.POST, tournament=self.tournament)
        form.instance.reservation = reservation
        if form.is_valid():
            form.save()
            messages.success(request, "Slot added.")
            return redirect(
                "rescue:reservation_slots", slug=self.tournament.slug, pk=reservation.pk
            )
        return self.render_to_response(self.get_context_data(create_form=form), status=400)


class RescueReservationSlotDeleteView(TeamServicesRequiredMixin, View):
    def post(self, request, *args, **kwargs):
        reservation = get_object_or_404(
            RescueReservation, pk=kwargs["pk"], tournament=self.tournament
        )
        slot = get_object_or_404(
            RescueReservationSlot, pk=kwargs["slot_pk"], reservation=reservation
        )
        slot.delete()
        messages.success(request, "Slot deleted.")
        return redirect("rescue:reservation_slots", slug=self.tournament.slug, pk=reservation.pk)


# ---------------------------------------------------------------------------
# Host: bookings-per-slot roster ("who is coming")
# ---------------------------------------------------------------------------


class RescueReservationBookingsView(TeamServicesRequiredMixin, TemplateView):
    """Read-only per-slot roster. The source's closest equivalent
    (``PUT /admin/:competitionId/:resvId``, ``routes/api/reservation.js``
    lines 277-331) lets a host wholesale-overwrite one slot's ``booked``
    array; this migration keeps this view strictly read-only (view-only
    scope per the migration plan for this slice -- a host who needs to
    free a spot cancels/rebooks through the team's own portal link, same
    as every other self-service surface in this app)."""

    template_name = "rescue/reservation_bookings.html"

    def get_context_data(self, **kwargs):
        ctx = super().get_context_data(**kwargs)
        reservation = get_object_or_404(
            RescueReservation, pk=self.kwargs["pk"], tournament=self.tournament
        )
        slots = list(
            reservation.slots.prefetch_related("bookings__team__league").annotate(
                booked_count=Count("bookings")
            )
        )
        ctx.update({"tournament": self.tournament, "reservation": reservation, "slots": slots})
        return ctx


# ---------------------------------------------------------------------------
# Team portal: slot grid + book/cancel
# ---------------------------------------------------------------------------


class RescueReservationPortalDetailView(TeamPortalMixin, View):
    """Team-facing slot grid + booking form. ``TeamPortalMixin``
    (``rescue/portal.py``) resolves ``self.tournament``/``self.team``/
    ``self.profile`` from the bearer token. Mirrors
    ``RescueSurveyFormView``'s structure -- see that view's docstring for
    the shared ``TeamPortalMixin`` idiom -- but simpler: no question tree,
    no file uploads, just "pick an open slot" / "cancel my slot"."""

    template_name = "rescue/reservation_portal.html"

    def _reservation(self):
        reservation = get_object_or_404(
            RescueReservation,
            pk=self.kwargs["reservation_pk"],
            tournament=self.tournament,
            enabled=True,
        )
        if not reservation.targets_team(self.team):
            raise Http404
        return reservation

    def _my_booking(self, reservation):
        return (
            RescueReservationBooking.objects.filter(reservation=reservation, team=self.team)
            .select_related("slot")
            .first()
        )

    def _caller_is_staff(self, request):
        # Staff who may manage reservations in the team's league keep their deadline
        # bypass when revisiting a team's portal link -- mirrors
        # RescueSurveyFormView._caller_is_staff exactly. Does NOT bypass the
        # enabled/targeting 404s above (same as Survey: the bypass only relaxes the
        # *write* gate on an otherwise-resolvable object).
        return request.user.is_authenticated and can(
            request.user, self.tournament, Cap.RESCUE_TEAM_SERVICES, league=self.team.league
        )

    def get(self, request, *args, **kwargs):
        return self._render(request, self._reservation())

    def post(self, request, *args, **kwargs):
        reservation = self._reservation()
        is_staff = self._caller_is_staff(request)
        if not is_staff and reservation.deadline_passed():
            return HttpResponseForbidden("The booking deadline for this reservation has passed.")

        if request.POST.get("action") == "cancel":
            return self._handle_cancel(request, reservation)
        return self._handle_book(request, reservation)

    def _handle_book(self, request, reservation):
        slot_pk = request.POST.get("slot_pk")
        slot = reservation.slots.filter(pk=slot_pk).first() if slot_pk else None
        if slot is None:
            messages.error(request, "The slot you selected is not available.")
            return self._render(request, reservation, status=400)
        try:
            book_slot(slot, self.team)
        except ReservationError as exc:
            messages.error(request, str(exc))
            return self._render(request, reservation, status=400)
        messages.success(request, "Slot booked.")
        return self._redirect(reservation)

    def _handle_cancel(self, request, reservation):
        booking = self._my_booking(reservation)
        if booking is None:
            raise Http404
        booking.delete()
        messages.success(request, "Booking cancelled.")
        return self._redirect(reservation)

    def _redirect(self, reservation):
        return redirect(
            "rescue:team_reservation",
            slug=self.tournament.slug,
            team_pk=self.team.pk,
            token=self.profile.access_token,
            reservation_pk=reservation.pk,
        )

    def _render(self, request, reservation, status=200):
        slots = list(reservation.slots.annotate(booked_count=Count("bookings")).order_by("start"))
        for slot in slots:
            slot.available = max(slot.capacity - slot.booked_count, 0)
        return render(
            request,
            self.template_name,
            {
                "tournament": self.tournament,
                "team": self.team,
                "profile": self.profile,
                "reservation": reservation,
                "slots": slots,
                "my_booking": self._my_booking(reservation),
                "deadline_passed": reservation.deadline_passed(),
            },
            status=status,
        )

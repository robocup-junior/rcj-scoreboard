"""The page Check-in (Shape 6): the list that checks volunteers in and hands out food vouchers, the
no-shows, the tournament's check-in points, the caterer's counts, and the site's default points
(site admins). The rules are in ``core.people.onsite`` and ``core.people.no_show``."""

from functools import cached_property

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView

from core.calendar.hours import availability_days, day_label
from core.forms.no_show import NoShowForm
from core.forms.onsite import CheckinPointForm
from core.ids import parse_pk as _int
from core.mixins import RoleRequiredMixin, SiteAdminRequiredMixin, TournamentLockedPostMixin
from core.people import no_show
from core.people.accommodation import kept_beds
from core.people.approvers import on_loc
from core.people.groups import in_leagues
from core.people.models import Person
from core.people.onsite import (
    OnsiteRefused,
    catering_counts,
    check_in,
    checks_in,
    delete_point,
    desk_rows,
    give_voucher,
    late_ids,
    load_bundled,
    next_position,
    no_show_ids,
    pick_day,
    points_of_day,
    registration_desk,
    take_voucher_back,
    undo_check_in,
)
from core.people.onsite_models import CheckinPoint, NoShow
from core.roles import Cap
from core.web.nav import safe_next_url
from core.web.saved_filters import (
    FilterSpec,
    filter_bar_context,
    leagues_cleaner,
    multi_cleaner,
    resolve_filters,
)
from core.web.ui import tab_list

#: core.web.saved_filters list key of the page Check-in.
ONSITE_LIST = "onsite"

#: Its "Show" filter: ``{key: (label, whether a row is shown)}``.
SHOW = {
    "all": ("Everyone", lambda row: True),
    "expected": ("Said they help that day", lambda row: row.expected),
    "not_arrived": ("Not arrived", lambda row: not row.arrived),
    "late": ("Should have arrived by now", lambda row: row.late),
    "arrived": ("Arrived", lambda row: row.arrived),
    "no_voucher": ("No voucher of the day", lambda row: row.voucher is None),
}


def _errors(form) -> str:
    return " ".join(error for errors in form.errors.values() for error in errors)


def no_shows(tournament):
    return NoShow.objects.filter(person__tournament=tournament)


def onsite_context(view) -> dict:
    """What the list of the page Check-in (``people/_onsite.html``) needs:
    one row per accepted volunteer with a cell per check-in point of the day and the day's food
    voucher (offered once they are checked in at the registration desk). ``day`` picks the day
    (today while the tournament runs; never saved); ``person`` (the Volunteer pick list),
    ``league`` and ``show`` (:data:`SHOW`) are the saved filter; the chips and Clear filters keep
    the day."""
    tournament, request = view.tournament, view.request
    day = pick_day(tournament, request.GET.get("day"))
    points = points_of_day(tournament, day)
    desk = registration_desk(tournament)
    rows = []
    if tournament.checkin_enabled or tournament.vouchers_enabled:
        rows = desk_rows(tournament, points, day, desk=desk)
    names = {  # the email tells two of the same name apart, for those who may see it
        str(row.person.pk): f"{row.person.full_name} ({row.person.email})"
        if view.runs
        else row.person.full_name
        for row in rows
    }
    spec = FilterSpec(
        key=ONSITE_LIST,
        fields={
            "person": multi_cleaner(names),
            "league": leagues_cleaner(tournament),
            "show": lambda raw: raw if raw in SHOW and raw != "all" else None,
        },
        multi=frozenset({"person", "league"}),
        carry=("day",),
    )
    state = resolve_filters(request, tournament, spec)
    values = state.values
    show = values.get("show", "all")
    if show == "late":
        late = late_ids(tournament)
        for row in rows:
            row.late = row.person.pk in late
    picked = {int(pk) for pk in values.get("person", ())}
    in_league = None
    if values.get("league"):
        people = in_leagues(tournament.people.all(), values["league"])
        in_league = set(people.values_list("pk", flat=True))
    shown = [
        row
        for row in rows
        if SHOW[show][1](row)
        and (not picked or row.person.pk in picked)
        and (in_league is None or row.person.pk in in_league)
    ]
    show_texts = {key: label for key, (label, _) in SHOW.items()}
    leagues = tournament.leagues.order_by("order", "abbrev")
    bar = filter_bar_context(
        spec,
        state,
        shown=len(shown),
        total=len(rows),
        noun="volunteer",
        choices=(("person", "Volunteer", names), ("show", "Show", show_texts)),
    )
    state.carry.pop("day", None)  # the form's Day pick list sends it; no hidden copy
    return {
        "day": day,
        "day_value": day.isoformat(),
        "day_choices": [(d.isoformat(), day_label(d)) for d in availability_days(tournament)],
        "points": points,
        "desk": desk,
        "show": show,
        "show_choices": list(show_texts.items()),
        "person_choices": list(names.items()),
        "leagues": leagues,
        **bar,
        "rows": shown,
        "total": len(rows),
        "arrived": sum(row.arrived for row in rows),
        "point_counts": [
            (point, sum(row.cells[i][1] is not None for row in rows))
            for i, point in enumerate(points)
        ],
        "vouchers": sum(row.voucher is not None for row in rows),
        "no_show_ids": no_show_ids(tournament, shown) if view.runs else set(),
    }


class PeopleLayoutMixin:
    """Everyone's layouts: table and grid."""

    @cached_property
    def layout(self) -> str:
        return "grid" if self.request.GET.get("view") == "grid" else "table"

    def layout_queries(self) -> dict[str, str]:
        """The current query under each layout, so switching keeps what was filtered."""
        queries = {}
        for layout in ("table", "grid"):
            params = self.request.GET.copy()
            params.pop("view", None)
            if layout != "table":
                params["view"] = layout
            queries[layout] = params.urlencode()
        return queries


class _OnsiteMixin(TournamentLockedPostMixin, RoleRequiredMixin):
    """The pages of Check-in, for those who manage all of a tournament's volunteers and the LOC
    (``runs``). A POST checks their role again under the tournament lock."""

    rechecks_rights = True
    rights_read = ("runs",)
    required_role = "the organizers and the local organizing committee"

    @cached_property
    def runs(self) -> bool:
        return Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps() or on_loc(
            self.request.user, self.tournament
        )

    def has_required_role(self, user, tournament) -> bool:
        return self.runs

    def onsite_tabs(self, active):
        """The tabs of whoever ``runs`` it; a committee has the check-in list alone."""
        if not self.runs:
            return []
        tournament = self.tournament
        spec = [("desk", "Check-in", self.url("tournament:onsite"))]
        if tournament.checkin_enabled or no_shows(tournament).exists():
            spec.append(("no_shows", "No-shows", self.url("tournament:onsite_no_shows")))
        if tournament.checkin_enabled:
            spec.append(("points", "Check-in points", self.url("tournament:onsite_points")))
        if tournament.asks_dietary:
            spec.append(("catering", "Catering", self.url("tournament:onsite_catering")))
        return tab_list(active, spec)


class OnsiteDeskView(_OnsiteMixin, TemplateView):
    """``on-site/``, the page Check-in: the accepted volunteers of one day. It posts a check-in, a
    voucher, or taking one back, for one of them (``person``) on ``day``, and returns to ``next``.
    A point with a day of its own checks in on that day; the voucher is of the picked day, and
    only for who is checked in at the registration desk.

    The league committees and whoever has a role that checks in (``Role.checks_in``) work here too,
    and see everyone, as any desk checks anyone in: names,
    days, check-ins and vouchers, never contact details (``core.views.volunteer_groups``)."""

    template_name = "people/onsite.html"
    required_role = (
        "the organizers, the local organizing committee, the league committees and those with a "
        "role that checks volunteers in"
    )

    def has_required_role(self, user, tournament) -> bool:
        return (
            self.runs or Cap.VOLUNTEERS_MANAGE in self.staff.caps() or checks_in(user, tournament)
        )

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            tabs=self.onsite_tabs("desk"),
            runs=self.runs,
            opens_people=Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps(),
            **onsite_context(self),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        post = request.POST
        action = post.get("action")
        person = tournament.people.filter(
            status=Person.Status.APPROVED, pk=_int(post.get("person"))
        ).first()
        point = tournament.checkin_points.filter(pk=_int(post.get("point"))).first()
        day = pick_day(tournament, post.get("day"))
        back = redirect(safe_next_url(request) or self.url("tournament:onsite"))
        if person is None:
            messages.error(request, "That volunteer is not on the list.")
            return back
        name = person.full_name
        try:
            if action == "checkin":
                warning = check_in(point, person, day, request.user)
                if warning:
                    messages.warning(request, warning)
                else:
                    messages.success(request, f"Checked {name} in at {point.name}.")
            elif action == "undo_checkin":
                if undo_check_in(point, person, day):
                    messages.success(request, f"Took back the check-in of {name} at {point.name}.")
            elif action == "voucher":
                give_voucher(person, day, request.user)
                messages.success(request, f"{name} got the voucher of {day_label(day)}.")
            elif action == "undo_voucher":
                if take_voucher_back(person, day):
                    messages.success(request, f"Took back the voucher of {name}.")
            else:
                messages.error(request, "Nothing to record.")
        except OnsiteRefused as exc:
            messages.error(request, str(exc))
        return back


class _PointsEditor:
    """Adding, changing and deleting the check-in points of one list: a tournament's
    (``points_tournament``) or the site's (``None``)."""

    points_tournament = None

    def point_list(self):
        return CheckinPoint.objects.filter(tournament=self.points_tournament)

    def point_forms(self):
        points = self.point_list()
        options = {"points": points, "tournament": self.points_tournament}
        rows = [
            (point, CheckinPointForm(instance=point, prefix=f"p{point.pk}", **options))
            for point in points.annotate(used=Count("checkins"))
        ]
        blank = CheckinPoint(tournament=self.points_tournament)
        return rows, CheckinPointForm(instance=blank, prefix="new", **options)

    def edit_points(self, request):
        points = self.point_list()
        action = request.POST.get("action")
        point = points.filter(pk=_int(request.POST.get("point"))).first()
        options = {"points": points, "tournament": self.points_tournament}
        if action == "delete" and point is not None:
            try:
                delete_point(point)
            except OnsiteRefused as exc:
                messages.error(request, str(exc))
            else:
                messages.success(request, f"Deleted the point {point.name}.")
        elif action == "add":
            blank = CheckinPoint(tournament=self.points_tournament, position=next_position(points))
            form = CheckinPointForm(request.POST, instance=blank, prefix="new", **options)
            self._save(request, form, "Added")
        elif action == "save" and point is not None:
            form = CheckinPointForm(request.POST, instance=point, prefix=f"p{point.pk}", **options)
            self._save(request, form, "Saved")
        elif action == "load" and self.points_tournament is None:
            added = load_bundled()
            messages.success(request, f"Added {added} default point{'s' if added != 1 else ''}.")
        else:
            messages.error(request, "Nothing to change.")
        return redirect(request.path)

    @staticmethod
    def _save(request, form, verb):
        if form.is_valid():
            point = form.save()
            messages.success(request, f"{verb} the point {point.name}.")
        else:
            messages.error(request, _errors(form))


class OnsitePointsView(_OnsiteMixin, _PointsEditor, TemplateView):
    """``on-site/points/``: the tournament's check-in points. A point with check-ins cannot be
    deleted, nor moved to other days."""

    template_name = "people/onsite_points.html"

    @property
    def points_tournament(self):
        return self.tournament

    def get_context_data(self, **kwargs):
        rows, new = self.point_forms()
        return super().get_context_data(
            tabs=self.onsite_tabs("points"), rows=rows, new_form=new, **kwargs
        )

    def locked_post(self, request, *args, **kwargs):
        return self.edit_points(request)


class OnsiteCateringView(_OnsiteMixin, TemplateView):
    """``on-site/catering/``: what the caterer needs, as counts without names."""

    template_name = "people/onsite_catering.html"
    http_method_names = ["get", "head", "options"]

    def get_context_data(self, **kwargs):
        context = {"tabs": self.onsite_tabs("catering")}
        if self.tournament.asks_dietary:
            counts, own, stated, total = catering_counts(self.tournament)
            context.update(counts=counts, own=own, stated=stated, total=total)
        return super().get_context_data(**context, **kwargs)


class NoShowsView(_OnsiteMixin, TemplateView):
    """``on-site/no-shows/``: the accepted volunteers who did not show up; POST undoes one."""

    template_name = "people/no_shows.html"

    def get_context_data(self, **kwargs):
        return super().get_context_data(
            tabs=self.onsite_tabs("no_shows"),
            rows=no_shows(self.tournament).select_related("person", "by"),
            beds=kept_beds(self.tournament).exists(),
            withdrawn=Person.Status.WITHDRAWN,
            opens_people=Cap.TOURNAMENT_VOLUNTEERS_MANAGE in self.staff.caps(),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        found = no_shows(self.tournament).filter(pk=_int(request.POST.get("no_show")))
        row = found.select_related("person__tournament", "person__user").first()
        if row is None:
            messages.error(request, "That no-show was undone already.")
        else:
            name = row.person.full_name
            if no_show.undo(row, by=request.user):
                messages.success(
                    request,
                    f"{name} is an accepted volunteer again, with their roles. If they were on "
                    "the local organizing committee, add them there again.",
                )
            else:
                messages.success(
                    request, f"Deleted the no-show of {name}. Nothing else about them changed."
                )
        return redirect(self.url("tournament:onsite_no_shows"))


class NoShowMarkView(_OnsiteMixin, TemplateView):
    """``on-site/no-shows/<pk>/``: mark one volunteer as a no-show, with the reason."""

    template_name = "people/no_show_mark.html"

    @property
    def person(self) -> Person:
        return get_object_or_404(self.tournament.people, pk=self.kwargs["pk"])

    def get_context_data(self, **kwargs):
        person = self.person
        kwargs.setdefault("form", NoShowForm())
        return super().get_context_data(
            person=person, confirm_refused=no_show.refusal(person), **kwargs
        )

    def locked_post(self, request, *args, **kwargs):
        form = NoShowForm(request.POST)
        if not form.is_valid():
            return self.render_to_response(self.get_context_data(form=form))
        person = self.person
        try:
            no_show.mark(person, by=request.user, **form.cleaned_data)
        except no_show.NoShowRefused as exc:
            messages.error(request, str(exc))
            return redirect(self.url("tournament:onsite"))
        messages.success(request, f"Marked {person.full_name} as a no-show.")
        return redirect(self.url("tournament:onsite_no_shows"))


class SiteCheckinPointsView(SiteAdminRequiredMixin, _PointsEditor, TemplateView):
    """``/checkin-points/``: the site's default check-in points, which a tournament copies when
    its organizers turn check-in on. Changing them changes no tournament's copy."""

    template_name = "people/checkin_points_site.html"

    def get_context_data(self, **kwargs):
        rows, new = self.point_forms()
        return super().get_context_data(rows=rows, new_form=new, empty=not rows, **kwargs)

    def post(self, request, *args, **kwargs):
        return self.edit_points(request)

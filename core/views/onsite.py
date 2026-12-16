"""On site (Shape 6) for those who manage all of a tournament's volunteers: the desk that checks
volunteers in and hands out food vouchers, the tournament's check-in points, the caterer's
counts, and the site's default points (site admins). The rules are in ``core.people.onsite``."""

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import redirect
from django.views.generic import TemplateView

from core.archive_views import TournamentLockedPostMixin
from core.calendar.hours import day_label, tournament_days
from core.forms.onsite import CheckinPointForm
from core.mixins import CapabilityRequiredMixin
from core.people.models import Person
from core.people.onsite import (
    OnsiteRefused,
    catering_counts,
    check_in,
    desk_rows,
    give_voucher,
    load_bundled,
    next_position,
    no_show_offered,
    pick_day,
    site_points,
    take_voucher_back,
    undo_check_in,
)
from core.people.onsite_models import CheckinPoint
from core.roles import Cap
from core.shorturl import SiteAdminRequiredMixin
from core.web.nav import safe_next_url
from core.web.saved_filters import FilterSpec, clean_text, filter_bar_context, resolve_filters
from core.web.ui import tab_items

#: core.web.saved_filters list key of the desk.
ONSITE_LIST = "onsite"

#: The desk's "Show" filter: ``{key: (label, whether a row is shown)}``.
SHOW = {
    "all": ("Everyone", lambda row: True),
    "expected": ("Said they help that day", lambda row: row.expected),
    "not_here": ("Not checked in here", lambda row: row.checkin is None),
    "here": ("Checked in here", lambda row: row.checkin is not None),
    "not_arrived": ("Not arrived", lambda row: not row.arrived),
}


def _int(value) -> int | None:
    try:
        return int(value)
    except TypeError, ValueError:
        return None


def _errors(form) -> str:
    return " ".join(error for errors in form.errors.values() for error in errors)


class _OnsiteMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def onsite_tabs(self, active):
        tournament = self.tournament
        spec = [("desk", "Desk", "tournament:onsite")]
        if tournament.checkin_enabled:
            spec.append(("points", "Check-in points", "tournament:onsite_points"))
        if tournament.asks_dietary:
            spec.append(("catering", "Catering", "tournament:onsite_catering"))
        return tab_items(self.request, spec, active, slug=tournament.slug)


class OnsiteDeskView(TournamentLockedPostMixin, _OnsiteMixin, TemplateView):
    """``on-site/``: the accepted volunteers for one check-in point and day, each with a check-in
    and a voucher button. ``point`` and ``day`` pick the desk; ``show`` (:data:`SHOW`) and ``q``
    (name or e-mail) are the saved filter. The voucher is always of the picked day; a point with
    a day of its own checks in on that day."""

    template_name = "people/onsite.html"

    filter_spec = FilterSpec(
        key=ONSITE_LIST,
        fields={"q": clean_text, "show": lambda raw: raw if raw in SHOW and raw != "all" else None},
        carry=("point", "day"),
    )

    def get_context_data(self, **kwargs):
        tournament = self.tournament
        get = self.request.GET
        points = list(tournament.checkin_points.all()) if tournament.checkin_enabled else []
        point = next((p for p in points if p.pk == _int(get.get("point"))), None)
        point = point or (points[0] if points else None)
        day = pick_day(tournament, get.get("day"))
        rows = []
        if point or tournament.vouchers_enabled:
            rows = desk_rows(tournament, point, day)
        state = resolve_filters(self.request, tournament, self.filter_spec)
        show = state.values.get("show", "all")
        query = state.values.get("q", "").casefold()
        shown = [
            row
            for row in rows
            if SHOW[show][1](row)
            and (query in row.person.full_name.casefold() or query in row.person.email.casefold())
        ]
        show_texts = {key: label for key, (label, _) in SHOW.items()}
        return super().get_context_data(
            tabs=self.onsite_tabs("desk"),
            point=point,
            point_value=str(point.pk) if point else "",
            day_value=day.isoformat(),
            point_choices=[
                (str(p.pk), f"{p.name} (each day)" if p.daily else p.name) for p in points
            ],
            day=day,
            day_choices=[(d.isoformat(), day_label(d)) for d in tournament_days(tournament)],
            show=show,
            show_choices=list(show_texts.items()),
            **filter_bar_context(
                self.filter_spec,
                state,
                shown=len(shown),
                total=len(rows),
                noun="volunteer",
                q_label="Name or e-mail",
                choices=(("show", "Show", show_texts),),
            ),
            rows=shown,
            total=len(rows),
            here=sum(row.checkin is not None for row in rows),
            expected=sum(bool(row.expected) for row in rows),
            arrived=sum(row.arrived for row in rows),
            vouchers=sum(row.voucher is not None for row in rows),
            no_show_offered=no_show_offered(tournament),
            **kwargs,
        )

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        post = request.POST
        action = post.get("action")
        person = Person.objects.filter(
            tournament=tournament, status=Person.Status.APPROVED, pk=_int(post.get("person"))
        ).first()
        point = None
        if tournament.checkin_enabled:
            point = tournament.checkin_points.filter(pk=_int(post.get("point"))).first()
        day = pick_day(tournament, post.get("day"))
        back = redirect(safe_next_url(request) or self.url("tournament:onsite"))
        if person is None:
            messages.error(request, "That volunteer is not on the list.")
            return back
        name = person.full_name
        try:
            if action in ("checkin", "undo_checkin") and point is None:
                messages.error(request, "Pick a check-in point first.")
            elif action == "checkin":
                warning = check_in(point, person, day, request.user)
                if warning:
                    messages.warning(request, warning)
                else:
                    messages.success(request, f"Checked {name} in at {point.name}.")
            elif action == "undo_checkin":
                if undo_check_in(point, person, day):
                    messages.success(request, f"Took back the check-in of {name}.")
            elif action in ("voucher", "undo_voucher") and not tournament.vouchers_enabled:
                messages.error(request, "Food vouchers are off for this tournament.")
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
    done = ""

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
            if used := point.checkins.count():
                messages.error(
                    request,
                    f"{point.name} has {used} check-in{'s' if used != 1 else ''}, so it stays.",
                )
            else:
                point.delete()
                messages.success(request, f"Deleted the point {point.name}.")
        elif action == "add":
            blank = CheckinPoint(tournament=self.points_tournament, position=next_position(points))
            form = CheckinPointForm(request.POST, instance=blank, prefix="new", **options)
            self._save(request, form, "Added")
        elif action == "save" and point is not None:
            form = CheckinPointForm(request.POST, instance=point, prefix=f"p{point.pk}", **options)
            if (
                form.is_valid()
                and form.changed_data
                and point.checkins.exists()
                and ({"daily", "day"} & set(form.changed_data))
            ):
                messages.error(
                    request,
                    f"{point.name} has check-ins, so it keeps its days. Add a new point instead.",
                )
            else:
                self._save(request, form, "Saved")
        elif action == "load" and self.points_tournament is None:
            added = load_bundled()
            messages.success(request, f"Added {added} default point{'s' if added != 1 else ''}.")
        else:
            messages.error(request, "Nothing to change.")
        return redirect(self.done)

    @staticmethod
    def _save(request, form, verb):
        if form.is_valid():
            point = form.save()
            messages.success(request, f"{verb} the point {point.name}.")
        else:
            messages.error(request, _errors(form))


class OnsitePointsView(TournamentLockedPostMixin, _OnsiteMixin, _PointsEditor, TemplateView):
    """``on-site/points/``: the tournament's check-in points. A point with check-ins cannot be
    deleted, nor moved to other days."""

    template_name = "people/onsite_points.html"

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.done = request.path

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
    """``on-site/catering/``: what the caterer needs, as counts and notes without names."""

    template_name = "people/onsite_catering.html"

    def get_context_data(self, **kwargs):
        context = {"tabs": self.onsite_tabs("catering")}
        if self.tournament.asks_dietary:
            counts, notes, stated, total = catering_counts(self.tournament)
            context.update(counts=counts, notes=notes, stated=stated, total=total)
        return super().get_context_data(**context, **kwargs)


class SiteCheckinPointsView(SiteAdminRequiredMixin, _PointsEditor, TemplateView):
    """``/checkin-points/``: the site's default check-in points, which a tournament copies when
    its organizers turn check-in on. Changing them changes no tournament's copy."""

    template_name = "people/checkin_points_site.html"

    def setup(self, request, *args, **kwargs):
        super().setup(request, *args, **kwargs)
        self.done = request.path

    def get_context_data(self, **kwargs):
        rows, new = self.point_forms()
        return super().get_context_data(
            rows=rows, new_form=new, empty=not site_points().exists(), **kwargs
        )

    def post(self, request, *args, **kwargs):
        return self.edit_points(request)

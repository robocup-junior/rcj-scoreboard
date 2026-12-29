"""On site (Shape 6) for those who manage all of a tournament's volunteers: the On site layout of
Everyone that checks volunteers in and hands out food vouchers, the tournament's check-in
points, the caterer's counts, and the site's default points (site admins). The rules are in
``core.people.onsite``."""

from functools import cached_property

from django.contrib import messages
from django.db.models import Count
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, ngettext
from django.views.generic import TemplateView, View

from core.calendar.hours import day_label, tournament_days
from core.forms.onsite import CheckinPointForm
from core.ids import parse_pk as _int
from core.mixins import CapabilityRequiredMixin, SiteAdminRequiredMixin, TournamentLockedPostMixin
from core.people.models import Person, in_leagues
from core.people.onsite import (
    OnsiteRefused,
    catering_counts,
    check_in,
    delete_point,
    desk_rows,
    give_voucher,
    load_bundled,
    next_position,
    no_show_ids,
    no_show_offered,
    pick_day,
    points_of_day,
    registration_desk,
    take_voucher_back,
    undo_check_in,
)
from core.people.onsite_models import CheckinPoint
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

#: core.web.saved_filters list key of the On site layout.
ONSITE_LIST = "onsite"

#: The On site layout's "Show" filter: ``{key: (label, whether a row is shown)}``.
SHOW = {
    "all": (gettext_lazy("Everyone"), lambda row: True),
    "expected": (gettext_lazy("Said they help that day"), lambda row: row.expected),
    "not_arrived": (gettext_lazy("Not arrived"), lambda row: not row.arrived),
    "arrived": (gettext_lazy("Arrived"), lambda row: row.arrived),
    "no_voucher": (gettext_lazy("No voucher of the day"), lambda row: row.voucher is None),
}


def _errors(form) -> str:
    return " ".join(str(error) for errors in form.errors.values() for error in errors)


def onsite_url(slug: str) -> str:
    """Everyone's On site layout, where the desk is."""
    return reverse("tournament:people", kwargs={"slug": slug}) + "?view=onsite"


def onsite_context(view) -> dict:
    """What Everyone's On site layout (``people/_onsite.html``) needs, for ``view`` (Everyone):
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
    names = {  # the e-mail tells two of the same name apart
        str(row.person.pk): f"{row.person.full_name} ({row.person.email})" for row in rows
    }
    spec = FilterSpec(
        key=ONSITE_LIST,
        fields={
            "person": multi_cleaner(names),
            "league": leagues_cleaner(tournament),
            "show": lambda raw: raw if raw in SHOW and raw != "all" else None,
        },
        multi=frozenset({"person", "league"}),
        carry=("view", "day"),
    )
    state = resolve_filters(request, tournament, spec)
    values = state.values
    show = values.get("show", "all")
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
    show_texts = {key: label for key, (label, _shows) in SHOW.items()}
    leagues = tournament.leagues.order_by("order", "abbrev")
    bar = filter_bar_context(
        spec,
        state,
        shown=len(shown),
        total=len(rows),
        noun="volunteer",
        choices=(("person", _("Volunteer"), names), ("show", _("Show"), show_texts)),
    )
    state.carry.pop("day", None)  # the form's Day pick list sends it; no hidden copy
    return {
        "day": day,
        "day_value": day.isoformat(),
        "day_choices": [(d.isoformat(), day_label(d)) for d in tournament_days(tournament)],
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
        "no_show_offered": no_show_offered(tournament),
        "no_show_ids": no_show_ids(tournament, shown),
    }


class PeopleLayoutMixin:
    """Everyone's layouts (table, grid, On site) for a view with ``is_host`` and ``sport``. The
    On site layout is for organizers on the whole tournament, not on one sport's page."""

    @cached_property
    def onsite_offered(self) -> bool:
        return self.is_host and not self.sport

    @cached_property
    def layout(self) -> str:
        view = self.request.GET.get("view")
        if view == "onsite" and self.onsite_offered:
            return "onsite"
        return "grid" if view == "grid" else "table"

    def layout_queries(self) -> dict[str, str]:
        """The current query under each layout, so switching keeps what was filtered."""
        queries = {}
        for layout in ("table", "grid", "onsite"):
            params = self.request.GET.copy()
            params.pop("view", None)
            if layout != "table":
                params["view"] = layout
            queries[layout] = params.urlencode()
        return queries


class _OnsiteMixin(CapabilityRequiredMixin):
    required_caps = Cap.TOURNAMENT_VOLUNTEERS_MANAGE

    def onsite_tabs(self, active):
        tournament = self.tournament
        spec = [("desk", _("Desk"), onsite_url(tournament.slug))]
        if tournament.checkin_enabled:
            spec.append(("points", _("Check-in points"), self.url("tournament:onsite_points")))
        if tournament.asks_dietary:
            spec.append(("catering", _("Catering"), self.url("tournament:onsite_catering")))
        return tab_list(active, spec)


class OnsiteDeskView(TournamentLockedPostMixin, _OnsiteMixin, View):
    """``on-site/``: what the On site layout of Everyone posts, a check-in, a voucher, or taking
    one back, for one accepted volunteer (``person``) on ``day``; it returns to ``next``. GET
    opens that layout. A point with a day of its own checks in on that day; the voucher is of
    the picked day, and only for who is checked in at the registration desk."""

    def get(self, request, *args, **kwargs):
        return redirect(onsite_url(self.tournament.slug))

    def locked_post(self, request, *args, **kwargs):
        tournament = self.tournament
        post = request.POST
        action = post.get("action")
        person = tournament.people.filter(
            status=Person.Status.APPROVED, pk=_int(post.get("person"))
        ).first()
        point = tournament.checkin_points.filter(pk=_int(post.get("point"))).first()
        day = pick_day(tournament, post.get("day"))
        back = redirect(safe_next_url(request) or onsite_url(tournament.slug))
        if person is None:
            messages.error(request, _("That volunteer is not on the list."))
            return back
        name = person.full_name
        try:
            if action == "checkin":
                warning = check_in(point, person, day, request.user)
                if warning:
                    messages.warning(request, warning)
                else:
                    messages.success(
                        request,
                        _("Checked %(name)s in at %(point)s.")
                        % {"name": name, "point": point.name},
                    )
            elif action == "undo_checkin":
                if undo_check_in(point, person, day):
                    messages.success(
                        request,
                        _("Took back the check-in of %(name)s at %(point)s.")
                        % {"name": name, "point": point.name},
                    )
            elif action == "voucher":
                give_voucher(person, day, request.user)
                messages.success(
                    request,
                    _("%(name)s got the voucher of %(day)s.")
                    % {"name": name, "day": day_label(day)},
                )
            elif action == "undo_voucher":
                if take_voucher_back(person, day):
                    messages.success(
                        request, _("Took back the voucher of %(name)s.") % {"name": name}
                    )
            else:
                messages.error(request, _("Nothing to record."))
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
                messages.success(request, _("Deleted the point %(name)s.") % {"name": point.name})
        elif action == "add":
            blank = CheckinPoint(tournament=self.points_tournament, position=next_position(points))
            form = CheckinPointForm(request.POST, instance=blank, prefix="new", **options)
            self._save(request, form, _("Added the point %(name)s."))
        elif action == "save" and point is not None:
            form = CheckinPointForm(request.POST, instance=point, prefix=f"p{point.pk}", **options)
            self._save(request, form, _("Saved the point %(name)s."))
        elif action == "load" and self.points_tournament is None:
            added = load_bundled()
            messages.success(
                request,
                ngettext("Added %(count)s default point.", "Added %(count)s default points.", added)
                % {"count": added},
            )
        else:
            messages.error(request, _("Nothing to change."))
        return redirect(request.path)

    @staticmethod
    def _save(request, form, done):
        """``done``: what is said once it is saved, with ``%(name)s``."""
        if form.is_valid():
            point = form.save()
            messages.success(request, done % {"name": point.name})
        else:
            messages.error(request, _errors(form))


class OnsitePointsView(TournamentLockedPostMixin, _OnsiteMixin, _PointsEditor, TemplateView):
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

    def get_context_data(self, **kwargs):
        rows, new = self.point_forms()
        return super().get_context_data(rows=rows, new_form=new, empty=not rows, **kwargs)

    def post(self, request, *args, **kwargs):
        return self.edit_points(request)

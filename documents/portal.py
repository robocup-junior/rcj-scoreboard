"""The team portal: where a signed-in team contact (or staff, via View as team) opens a team's
Overview, Submissions and Handouts tabs (the Overview holds the team's read-only calendar).

There is no private link: ``/t/<slug>/team/<team_pk>/`` needs a visitor who is a registered
contact of that team (``core.teams.contacts.linked_teams``), or staff who may view as team. An
anonymous visitor is sent to the contact sign-in and back; anyone else is told the team does not
exist.
"""

import contextlib
import json
from datetime import datetime
from urllib.parse import urlsplit

from django.contrib import messages
from django.contrib.auth.views import redirect_to_login
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import Resolver404, resolve, reverse
from django.utils import timezone
from django.utils.translation import gettext, pgettext_lazy
from django.utils.translation import gettext_lazy as _
from django.views.generic import View

from core.activity.audit import audit_context
from core.archive import locks_tournament
from core.calendar.public import page_context, team_data
from core.mixins import archive_lock, refusing_late_archive
from core.models import Team, Tournament, UserPreference
from core.roles import Cap
from core.scopes import can
from core.teams.contacts import linked_teams
from core.web.nav import safe_next_url
from core.web.ui import tab_items
from documents.file_serving import file_kind
from documents.models import Document, Submission, items_for_team
from documents.submit import status_of

_VIEW_AS_TEAM_CAPS = (Cap.TEAM_RESOURCES, Cap.DOCS_CONFIGURE)

#: The portal's tabs, in order: (key, label, url name).
PORTAL_TABS = (
    ("overview", _("Overview"), "portal:home"),
    ("documents", _("Submissions"), "portal:documents"),
    ("files", _("Handouts"), "portal:files"),
)
#: How many upcoming events the Overview shows.
OVERVIEW_EVENTS = 5
_FILES_SEEN_KEY = "portal_files_seen"

#: The autosave delays a person may pick (seconds); the default is 5. Stored per user, for the
#: whole site, with the other preferences.
AUTOSAVE_CHOICES = (1, 3, 5, 10)
AUTOSAVE_DEFAULT = 5
_AUTOSAVE_KEY = "portal_autosave_seconds"


def autosave_seconds(user) -> int:
    row = UserPreference.objects.filter(user=user, tournament=None, key=_AUTOSAVE_KEY).first()
    seconds = row.value.get("seconds") if row else None
    return seconds if seconds in AUTOSAVE_CHOICES else AUTOSAVE_DEFAULT


def _seen_key(team):
    return f"{_FILES_SEEN_KEY}:{team.pk}"


def mark_files_seen(user, team, at):
    UserPreference.objects.update_or_create(
        user=user,
        tournament=team.league.tournament,
        key=_seen_key(team),
        defaults={"value": {"seen_at": at.isoformat()}},
    )


def files_for_visitor(team, user):
    """The Cabinet files ``team`` can see, newest first, each with ``is_new``: added since
    ``user`` last opened this team's Handouts (None = never: all new). Per person and per team, so
    a second contact, or the same contact's other team, keeps its own mark."""
    from documents.cabinet import team_cabinet_files

    row = UserPreference.objects.filter(
        user=user, tournament=team.league.tournament, key=_seen_key(team)
    ).first()
    seen = datetime.fromisoformat(row.value["seen_at"]) if row else None
    files = list(team_cabinet_files(team).order_by("-created_at", "-pk"))
    for cabinet_file in files:
        cabinet_file.is_new = seen is None or cabinet_file.created_at > seen
    return files


#: Status key -> (label, pill class, action) of a Submissions row. A document that can no longer
#: be edited reads "View" instead of its action.
_STATUS_ROWS = {
    "missing": (_("Missing"), "mute", pgettext_lazy("button", "Start")),
    "draft": (_("In progress"), "accent", pgettext_lazy("button", "Continue")),
    "changed": (_("Changes not submitted"), "accent", pgettext_lazy("button", "Continue")),
    "submitted": (_("Handed in"), "ok", pgettext_lazy("button", "Open")),
    "late": (_("Handed in late"), "mute", pgettext_lazy("button", "Open")),
}
_VIEW_ACTION = pgettext_lazy("button", "View")


#: Status keys of a document that is still to do, and of one with a hand-in on record.
OPEN_STATUSES = ("missing", "draft", "changed")
_HANDED_IN = ("submitted", "late", "changed")


def answer_file_info(tournament, team, config, stored) -> dict:
    """What the team page and the upload endpoint tell about the draft file ``stored``: its id,
    name and size, the download ``url``, the ``view_url`` that shows it inline and its ``kind``
    (``documents.file_serving.file_kind``)."""
    try:
        size = stored.file.size
    except OSError:
        size = None
    base = reverse(
        "portal:answer_file",
        kwargs={"slug": tournament.slug, "team_pk": team.pk, "pk": config.pk},
    )
    url = f"{base}?question_id={stored.question_id}&file={stored.pk}"
    return {
        "id": stored.pk,
        "name": stored.original_name,
        "size": size,
        "url": url,
        "view_url": f"{url}&inline=1",
        "kind": file_kind(stored.original_name),
    }


def document_rows(team):
    """One row per document that is on for ``team``: the config, the draft's ``status_of``, the
    deadline and where it leads. Nothing is created: a document never opened has no Submission
    yet, and reads as missing."""
    configs = list(items_for_team(team, on=True))
    drafts = {
        s.document_id: s
        for s in Submission.objects.filter(team=team, document__in=configs).prefetch_related(
            "files", "versions"
        )
    }
    tournament = team.league.tournament
    now = timezone.now()
    rows = []
    for config in configs:
        submission = drafts.get(config.pk) or Submission(team=team, document=config)
        status = status_of(submission)
        label, pill, action = _STATUS_ROWS[status["key"]]
        deadline = submission.effective_deadline(config)
        editable = not tournament.is_archived and submission.is_editable(config)
        overdue = bool(deadline) and deadline < now
        rows.append(
            {
                "config": config,
                "status": status,
                "label": label,
                "pill": pill,
                "action": action if editable else _VIEW_ACTION,
                "required": config.requirement == Document.Requirement.REQUIRED,
                "deadline": deadline,
                "overdue": overdue,
                "closed": overdue and not editable,
                "url": reverse(
                    "portal:document",
                    kwargs={"slug": tournament.slug, "team_pk": team.pk, "pk": config.pk},
                ),
            }
        )
    return rows


def portal_url(team, tournament=None) -> str:
    """The portal home of ``team``: a path from the site root, no token. A team contact opens it
    signed in; staff open it with View as team. ``tournament`` is the team's, when the caller
    has it (a list of teams then costs no query per team)."""
    tournament = tournament or team.league.tournament
    return reverse("portal:home", kwargs={"slug": tournament.slug, "team_pk": team.pk})


def can_view_as_team(user, team, tournament=None) -> bool:
    """Who may open ``team``'s portal as the team: hosts and site admins, and anyone holding team
    resources or document setup in the team's league. Reviewers alone may not."""
    tournament = tournament or team.league.tournament
    return any(can(user, tournament, cap, league=team.league) for cap in _VIEW_AS_TEAM_CAPS)


def can_view_as_team_cached(request, team, tournament=None) -> bool:
    """``can_view_as_team``, worked out once per league and request: a page that asks for the
    view's Actions column and for every row's View as team shares the answer."""
    cache = request.__dict__.setdefault("_view_as_team_cache", {})
    if team.league_id not in cache:
        cache[team.league_id] = can_view_as_team(request.user, team, tournament)
    return cache[team.league_id]


# The page the View as team banner's back link leads to, by the view behind it; a key of
# ``_BACK_LINKS``.
_BACK_LABELS = (
    ("documents:teams", "Team access"),  # not translated
    ("documents:", "Documents"),  # not translated
    ("cabinet:", "Cabinet"),  # not translated
    ("tournament:team_", "Teams"),  # not translated
)
_BACK_FALLBACK = "the team list"  # not translated
#: The whole link text for each: a language may need another form of the name in the sentence.
_BACK_LINKS = {
    "Team access": _("Back to Team access"),  # not translated (the key)
    "Documents": _("Back to Documents"),  # not translated (the key)
    "Cabinet": _("Back to Cabinet"),  # not translated (the key)
    "Teams": _("Back to Teams"),  # not translated (the key)
    _BACK_FALLBACK: _("Back to the team list"),
}


def back_label(url) -> str:
    """ "Teams", "Cabinet", "Team access" or "Documents" for the staff page ``url`` is, else "the
    team list": always the English name, the key of the link's text in ``_BACK_LINKS``."""
    try:
        name = resolve(urlsplit(url).path).view_name
    except Resolver404:
        return _BACK_FALLBACK
    return next(
        (label for prefix, label in _BACK_LABELS if name.startswith(prefix)), _BACK_FALLBACK
    )


class TeamPortalMixin:
    """Resolve the tournament, team and who is looking, for every portal request.

    The visitor must be signed in. A registered contact of the team is the team. Staff who may
    view as team (``can_view_as_team``) see the same portal under a banner, may act in it, and
    are recorded as themselves with the team named; the deadline and per-team "enabled"
    gates do not stop them. Both are checked afresh on every request; a contact has no
    staff rights, whatever they open.
    """

    def dispatch(self, request, *args, **kwargs):
        user = request.user
        if not user.is_authenticated:
            # Before any lookup: the answer must not tell whether the team or tournament exists.
            return redirect_to_login(request.get_full_path(), reverse("accounts:login"))
        self.tournament = get_object_or_404(Tournament, slug=kwargs["slug"])
        self.team = get_object_or_404(
            Team.objects.select_related("league__tournament"),
            pk=kwargs["team_pk"],
            league__tournament=self.tournament,
        )
        is_contact = linked_teams(user).filter(pk=self.team.pk).exists()
        self.viewing_as_staff = not is_contact and can_view_as_team(user, self.team)
        if not (is_contact or self.viewing_as_staff):
            raise Http404
        if locked := archive_lock(self, request, self.tournament, back_url=portal_url(self.team)):
            return locked
        # Every write of a portal request names the team's portal; the actor is the signed-in
        # user, and staff acting as the team say so.
        audit_data = {
            "source": "portal",
            "via_portal": {"team": self.team.pk, "name": self.team.name},
        }
        self.view_as_team = None
        if self.viewing_as_staff:
            audit_data |= {"team": self.team.pk, "as_team": True}
            back_url = self._back_url()
            self.view_as_team = {
                "team": self.team,
                "back_url": back_url,
                "back_text": _BACK_LINKS[back_label(back_url)],
                "closed_since": None,
            }
        with audit_context(additional_data=audit_data):
            # An archive that lands after the check above is refused on the locked row (423).
            return refusing_late_archive(request, super().dispatch, *args, **kwargs)

    def _back_url(self):
        """Where the View as team banner leads back to: the staff page the link came from
        (``?next=``, kept in the session for the portal pages after it), else the team list."""
        key = f"view_as_back_{self.team.pk}"
        back = safe_next_url(self.request)
        if back:
            self.request.session[key] = back
        return self.request.session.get(key) or reverse(
            "tournament:team_list_all", kwargs={"slug": self.tournament.slug}
        )

    def note_closed_for_teams(self, since):
        """The page's gate is shut for teams since ``since`` (``deadline_html``): the View as team
        banner says so."""
        if self.view_as_team is not None:
            self.view_as_team["closed_since"] = since

    def staff_can(self, cap):
        """Whether staff viewing as the team hold ``cap`` in its league: they bypass the deadline
        and "enabled" gates that apply to the team itself. A contact never does."""
        return self.viewing_as_staff and can(
            self.request.user, self.tournament, cap, league=self.team.league
        )

    #: The key of the tab this page belongs to (``PORTAL_TABS``); "" for a page below none.
    portal_tab = ""

    def portal_context(self, **extra):
        """What every portal template shows: the tournament, the team, the banner's data and the
        tab bar."""
        return {
            "tournament": self.tournament,
            "team": self.team,
            "view_as_team": self.view_as_team,
            "tabs": tab_items(
                self.request,
                PORTAL_TABS,
                self.portal_tab,
                slug=self.tournament.slug,
                team_pk=self.team.pk,
            ),
            **extra,
        }


class TeamPortalHomeView(TeamPortalMixin, View):
    """Overview: what the team still has to do, what is coming up, new files, and how to stay up
    to date (the visitor's own schedule emails and the team's calendar link)."""

    portal_tab = "overview"
    template_name = "portal/overview.html"

    def get(self, request, *args, **kwargs):
        from core.ical.views import is_host, team_calendar
        from core.notifications.optin import own_toggle
        from core.teams.schedule import team_schedule

        rows = document_rows(self.team)
        required = [r for r in rows if r["required"]]
        handed_in = [r for r in required if r["status"]["key"] in _HANDED_IN]
        return render(
            request,
            self.template_name,
            self.portal_context(
                # Required documents first; an optional one stays on the list until handed in.
                todo=sorted(
                    (r for r in rows if r["status"]["key"] in OPEN_STATUSES),
                    key=lambda r: not r["required"],
                ),
                handed_in=[r for r in rows if r["status"]["key"] not in OPEN_STATUSES],
                required_count=len(required),
                handed_in_count=len(handed_in),
                events=team_schedule(self.team)["upcoming"][:OVERVIEW_EVENTS],
                new_file_count=sum(f.is_new for f in files_for_visitor(self.team, request.user)),
                # Staff viewing as the team must not switch their own emails by accident.
                notify=None if self.viewing_as_staff else own_toggle(request.user, self.tournament),
                # The team's own calendar link: shown here, made from here.
                calendar=team_calendar(request, self.team),
                calendar_action_url=reverse(
                    "portal:calendar",
                    kwargs={"slug": self.tournament.slug, "team_pk": self.team.pk},
                ),
                calendar_is_host=is_host(request.user, self.tournament),
                # The team's read-only calendar card (#178); its items come from calendar_data.
                calendar_card=page_context(
                    self.tournament,
                    reverse(
                        "portal:calendar_data",
                        kwargs={"slug": self.tournament.slug, "team_pk": self.team.pk},
                    ),
                ),
            ),
        )


class TeamPortalDocumentsView(TeamPortalMixin, View):
    """Submissions: every document that is on for the team, with its status."""

    portal_tab = "documents"
    template_name = "portal/documents.html"

    def get(self, request, *args, **kwargs):
        return render(
            request, self.template_name, self.portal_context(rows=document_rows(self.team))
        )


class TeamPortalCalendarDataView(TeamPortalMixin, View):
    """GET JSON: the team's own matches, runs and calendar items as the team sees them
    (``core.calendar.public.team_data``), for the Overview's calendar card."""

    def get(self, request, *args, **kwargs):
        return JsonResponse(team_data(self.team))


class AutosaveSettingView(TeamPortalMixin, View):
    """POST JSON ``{"seconds": 1|3|5|10}``: how long the document form waits after typing before
    it saves, for the signed-in person. 400 for any other number."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        seconds = None
        if request.content_type == "application/json":
            with contextlib.suppress(ValueError, AttributeError):
                seconds = json.loads(request.body or b"{}").get("seconds")
        if isinstance(seconds, bool) or seconds not in AUTOSAVE_CHOICES:
            choices = ", ".join(str(n) for n in AUTOSAVE_CHOICES)
            error = gettext("Choose %(choices)s seconds.") % {"choices": choices}
            return JsonResponse({"error": error}, status=400)
        UserPreference.objects.update_or_create(
            user=request.user,
            tournament=None,
            key=_AUTOSAVE_KEY,
            defaults={"value": {"seconds": seconds}},
        )
        return JsonResponse({"seconds": seconds})


class TeamPortalCalendarView(TeamPortalMixin, View):
    """POST ``action`` = create / language / rotate / revoke the team's own calendar link, from its portal
    Overview: a team's feed is public-facing, so only a host replaces or turns it off. Under the
    tournament lock, so an archived tournament refuses it."""

    http_method_names = ["post"]

    @locks_tournament
    def post(self, request, *args, **kwargs):
        from core.ical import links
        from core.ical.views import is_host

        action = request.POST.get("action")
        if action in ("rotate", "revoke") and not is_host(request.user, self.tournament):
            messages.error(
                request,
                gettext(
                    "Only the organizers can replace or turn off a team's calendar link, because "
                    "other people may be subscribed to it. Ask them if it has leaked."
                ),
            )
            return redirect(portal_url(self.team))
        message = links.apply_action(
            action,
            self.tournament,
            "team",
            team=self.team,
            actor=request.user,
            language=request.POST.get("language", ""),
        )
        if message is None:
            messages.error(request, gettext("Choose what to do with the calendar link."))
        else:
            messages.success(request, message)
        return redirect(portal_url(self.team))

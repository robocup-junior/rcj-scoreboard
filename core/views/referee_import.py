"""Bulk referee CSV / JSON import: upload + preview, then a transactional confirm.

Gated like the rest of the referee roster: ``referees.manage`` in soccer.
"""

import datetime
import uuid
import zoneinfo
from decimal import Decimal

from django.contrib import messages
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.shortcuts import redirect, render
from django.utils.translation import gettext as _
from django.utils.translation import gettext_lazy, pgettext_lazy

from core.activity.audit import import_context
from core.affiliation import region_name
from core.archive import lock_tournament
from core.csv_safe import csv_safe
from core.forms.referee import RefereeImportUploadForm
from core.mixins import CapabilityRequiredMixin
from core.models import League, Person, PersonAvailability, Team
from core.notifications import optin
from core.people.availability import check_window_in_tournament, format_window
from core.people.default_roles import (
    chosen_roles,
    grant_default_roles,
    may_move_account,
    role_ticks,
    send_outbox,
)
from core.people.service import (
    give_referee_role,
    new_referee_joins,
    referee_email_holder,
    review_drop_warning,
    set_account,
    set_status,
)
from core.referees.csv_import import (
    COLUMNS,
    assignment_problems,
    current_data,
    full_name,
    normalize_name,
    parse_referee_file,
    referee_email,
)
from core.referees.windows import windows_from_iso
from core.roles import Cap, Sport
from core.web.csv_import import (
    CsvImportConfirmView,
    CsvImportUploadView,
    CsvTemplateDownloadView,
)
from soccer.models import (
    Referee,
    RefereeLeagueEligibility,
)
from soccer.referees.assignments import (
    ImportNeedsConfirmation,
    UnassignNeedsConfirmation,
    affiliation_conflicts_if,
    conflicted_assignments,
    settle_affiliation_conflicts,
    update_conflicts,
)

# ``ParsedRow.diff`` keys, in the words the upload guide uses.
_DIFF_LABELS = {
    "name": gettext_lazy("name"),
    "active": gettext_lazy("active"),
    "experience": gettext_lazy("experience"),
    "past_events": gettext_lazy("past tournaments"),
    "organizations": gettext_lazy("organizations"),
    "regions": gettext_lazy("regions"),
    "eligible_leagues": gettext_lazy("leagues"),
    "available_windows": gettext_lazy("available"),
    "cannot_host": gettext_lazy("can't referee"),
    "login_email": gettext_lazy("sign-in email"),
    "notify_consent": gettext_lazy("schedule emails"),
}
# ``ParsedRow.errors`` keys: the file's columns plus the row-level checks.
_ERROR_LABELS = {
    "first_name": gettext_lazy("First name"),
    "last_name": gettext_lazy("Last name"),
    "active": gettext_lazy("Active"),
    "experience": gettext_lazy("Experience"),
    "past_events": gettext_lazy("Past tournaments"),
    "organizations": gettext_lazy("Organizations"),
    "regions": gettext_lazy("Regions"),
    "eligible_leagues": gettext_lazy("Leagues"),
    "available_windows": gettext_lazy("Available"),
    "cannot_host": gettext_lazy("Can't referee"),
    "login_email": gettext_lazy("Sign-in email"),
    "notify_consent": gettext_lazy("Notify consent"),
    "name": gettext_lazy("Name"),
    "assignments": gettext_lazy("Match assignments"),
    "unassign": pgettext_lazy("referee import", "Unassigned"),
    "replaced_windows": gettext_lazy("Availability replaced"),
    "__all__": gettext_lazy("Row"),
}
# ``ParsedRow.data`` key -> the file column that supplies it.
_COLUMN_OF = {
    "active": "active",
    "experience": "experience",
    "past_events": "past_events",
    "organizations": "organizations",
    "regions": "regions",
    "league_ids": "eligible_leagues",
    "windows": "available_windows",
    "conflict_team_ids": "cannot_host",
}
_MAX_PROBLEMS_SHOWN = 3


def _session_key_for(tournament):
    return f"referee_import:{tournament.pk}"


def _labelled(labels, texts) -> list[tuple[str, str]]:
    """``(label, text)`` pairs as plain strings: the rows are kept in the JSON session."""
    return [(str(labels[key]), text) for key, text in texts.items()]


def _display_rows(rows, tournament) -> list[dict]:
    """JSON-safe preview rows: league codes, team names and windows already spelled out."""
    counted = set(
        Referee.objects.filter(
            pk__in=[row.existing_pk for row in rows if "past_events" in row.diff],
            past_events__isnull=False,
        ).values_list("pk", flat=True)
    )
    tz = zoneinfo.ZoneInfo(tournament.timezone)
    leagues = dict(League.objects.filter(tournament=tournament).values_list("pk", "abbrev"))
    teams = dict(Team.objects.filter(league__tournament=tournament).values_list("pk", "name"))
    display = []
    for row in rows:
        data = row.data
        display.append(
            {
                "row_number": row.row_number,
                "action": row.action,
                "name": full_name(data),
                "leagues": [leagues.get(pk, f"#{pk}") for pk in data.get("league_ids", [])],
                "windows": [
                    format_window(start, end, tz)
                    for start, end in windows_from_iso(data.get("windows", []))
                ],
                "teams": [teams.get(pk, f"#{pk}") for pk in data.get("conflict_team_ids", [])],
                # ``None`` when the row could not be read that far; an overwrite also
                # carries "before → after" when the file changes the value.
                "active": data.get("active"),
                "active_change": row.diff.get("active", ""),
                "experience": data.get("experience"),
                "experience_change": row.diff.get("experience", ""),
                "past_events": data.get("past_events"),
                "past_events_change": row.diff.get("past_events", ""),
                # The file would replace a number already stored: ask which one to take.
                "past_events_ask": row.existing_pk in counted,
                "organizations": data.get("organizations") or [],
                "organizations_change": row.diff.get("organizations", ""),
                "regions": [region_name(code) for code in data.get("regions") or []],
                "regions_change": row.diff.get("regions", ""),
                "errors": _labelled(_ERROR_LABELS, row.errors),
                "warnings": _labelled(_ERROR_LABELS, row.warnings),
                "changes": _labelled(_DIFF_LABELS, row.diff),
            }
        )
    return display


def _unlinking_names(tournament, rows, columns) -> list[str]:
    """Names of linked referees whose row leaves the login email blank: the file would
    unlink their account, so the preview asks for a tick before that happens."""
    if "login_email" not in columns:
        return []
    updates = [r for r in rows if r.action == "update" and not r.data.get("login_email")]
    if not updates:
        return []
    linked = set(
        Referee.objects.filter(
            tournament=tournament,
            pk__in=[r.existing_pk for r in updates],
            person__user__isnull=False,
        ).values_list("pk", flat=True)
    )
    return [full_name(r.data) for r in updates if r.existing_pk in linked]


def _team_conflicts(rows) -> list[dict]:
    """The upcoming matches the file's new "can't referee" teams take an assigned referee off
    (``ParsedRow.data["unassign_matches"]``), for the preview's confirm box."""
    return [
        {"referee": full_name(row.data), "match": line["match"], "teams": line["teams"]}
        for row in rows
        if row.action == "update"
        for line in row.data.get("unassign_matches", [])
    ]


def _preview_context(view, display_rows, summary, **extra) -> dict:
    post = view.request.POST if view.request.method == "POST" else {}
    ticked = post.getlist("grant_roles") if post.get("grant_roles_shown") else None
    return {
        **view.scope_context(),
        # U007: the roles a row's login email grants once it links (default: all but host).
        "role_ticks": role_ticks(view.tournament, view.request.user, ticked=ticked),
        "rows": display_rows,
        "summary": summary,
        "has_errors": summary["error"] > 0,
        "overwrites": [row for row in display_rows if row["action"] == "update"],
        "importable": summary["create"] + summary["update"],
        # Stashed preview rows from before warnings existed have no "warnings" key.
        "warned_count": sum(1 for row in display_rows if row.get("warnings")),
        "inactive_count": sum(
            1
            for row in display_rows
            if row["action"] in ("create", "update") and row.get("active") is False
        ),
        # One tick unassigns both kinds: a new "can't referee" team and a new affiliation match.
        "unassign_count": len(extra.get("team_conflicts", []))
        + len(extra.get("affiliation_conflicts", [])),
        **extra,
    }


def _write_affiliations(tournament, rows, columns) -> None:
    """The organization and region cells of the update rows, as the confirm would save them."""
    fields = [field for field in ("organizations", "regions") if field in columns]
    if not fields:
        return
    for row in rows:
        if row.action != "update":
            continue
        referee = Referee.objects.get(pk=row.existing_pk, tournament=tournament)
        for field in fields:
            setattr(referee, field, row.data[field])
        referee.save()


def template_rows(tournament) -> list[list[str]]:
    """Two example rows that preview cleanly here: this tournament's own league codes and a
    window on its first day (a second one on day two when the tournament has one)."""
    leagues = list(tournament.leagues.order_by("order", "abbrev"))
    soccer = [league for league in leagues if league.league_type == League.Type.SOCCER]
    codes = [league.abbrev for league in soccer or leagues]
    day_one = tournament.start_date
    windows = [f"{day_one:%Y-%m-%d} 09:00-17:00"]
    if tournament.end_date > day_one:
        windows.append(f"{day_one + datetime.timedelta(days=1):%Y-%m-%d} 09:00-12:00")
    # League codes are host-typed; everything else here is a literal or a date.
    return [
        [
            "Mia",  # not translated
            "Schulz",  # not translated
            "yes",
            "3.5",
            "4",
            "Gymnasium Nord; Robo Club Zilina",  # not translated
            "Slovakia",  # not translated
            csv_safe(", ".join(codes[:2])),
            "; ".join(windows),
            "",
            "",
            "",
        ],
        [
            *("Tim", "Roth", "yes", "", "", "", ""),  # not translated
            csv_safe(", ".join(codes[:1])),
            *("", "", "", ""),
        ],
    ]


class _RefereeImportAccessMixin(CapabilityRequiredMixin):
    required_caps = Cap.REFEREES_MANAGE
    capability_sport = Sport.SOCCER


class RefereeImportTemplateView(_RefereeImportAccessMixin, CsvTemplateDownloadView):
    """The ready-made template, written for this tournament so it uploads unchanged."""

    columns = COLUMNS

    def get_filename(self) -> str:
        return f"referees-{self.tournament.slug}.csv"

    def get_rows(self):
        return template_rows(self.tournament)


class RefereeImportUploadView(_RefereeImportAccessMixin, CsvImportUploadView):
    """Whole-file errors re-render the upload form; otherwise show the preview.

    Only a preview without row errors is stashed in the session for confirm.
    """

    form_class = RefereeImportUploadForm
    file_field_name = "file"
    template_name = "referee/import_upload.html"
    preview_template_name = "referee/import_preview.html"
    submit_label = gettext_lazy("Preview import")

    def get_form_title(self):
        return _("Import referees")

    def get_cancel_url(self):
        return self.url("tournament:referee_list")

    def get_context_data(self, **kwargs):
        day = self.tournament.start_date
        next_day = day + datetime.timedelta(days=1)
        return super().get_context_data(
            overnight_example=f"{day:%Y-%m-%d} 20:00 - {next_day:%Y-%m-%d} 00:00", **kwargs
        )

    def session_key(self) -> str:
        return _session_key_for(self.tournament)

    def parse_upload(self, uploaded_file):
        return parse_referee_file(uploaded_file, uploaded_file.name, self.tournament)

    def prepare_preview(self, parsed):
        display_rows = _display_rows(parsed.rows, self.tournament)
        preview_id = uuid.uuid4().hex
        has_errors = parsed.summary["error"] > 0
        # New organizations or regions can put assigned referees in conflict with a team.
        affiliation_conflicts = (
            []
            if has_errors
            else affiliation_conflicts_if(
                self.tournament.pk,
                lambda: _write_affiliations(self.tournament, parsed.rows, parsed.columns),
                referee_ids=[row.existing_pk for row in parsed.rows if row.existing_pk],
            )
        )
        team_conflicts = [] if has_errors else _team_conflicts(parsed.rows)
        unlinks = _unlinking_names(self.tournament, parsed.rows, parsed.columns)
        context = _preview_context(
            self,
            display_rows,
            parsed.summary,
            preview_id=preview_id,
            file_warnings=parsed.file_warnings,
            affiliation_conflicts=affiliation_conflicts,
            team_conflicts=team_conflicts,
            unlinks=unlinks,
        )
        stash = None
        if not context["has_errors"] and context["importable"]:
            stash = {
                "preview_id": preview_id,
                "timezone": self.tournament.timezone,
                "rows": [
                    {
                        "row_number": row.row_number,
                        "action": row.action,
                        "data": row.data,
                        "existing_pk": row.existing_pk,
                    }
                    for row in parsed.rows
                ],
                "summary": parsed.summary,
                "columns": sorted(parsed.columns),
                "preview_rows": display_rows,
                "affiliation_conflicts": affiliation_conflicts,
                "team_conflicts": team_conflicts,
                "unlinks": unlinks,
            }
        return context, stash


class _ImportAborted(Exception):
    """Raised inside the transaction to roll back with a user-facing reason."""


class RefereeImportConfirmView(_RefereeImportAccessMixin, CsvImportConfirmView):
    """Apply the stashed rows atomically; overwrites need an explicit tick."""

    log_prefix = "referee_import"
    import_url_name = "tournament:referee_import"

    def post(self, request, *args, **kwargs):
        key = _session_key_for(self.tournament)
        stash = request.session.get(key)
        if not stash:
            # Usually Back + Import after a confirm that already went through, so not an error.
            messages.info(
                request,
                _("Nothing to import — this file was already imported or the preview expired."),
            )
            return redirect(self.url("tournament:referee_import"))
        if request.POST.get("preview_id") != stash["preview_id"]:
            # Another tab uploaded a newer file; keep its stash so that preview still works.
            return self.fail(
                _(
                    "This preview is out of date because a newer file was uploaded. "
                    "Confirm the latest preview instead."
                )
            )
        if stash["timezone"] != self.tournament.timezone:
            # Windows were read as local times in the old zone; saving them would shift them.
            request.session.pop(key)
            return self.fail(
                _(
                    "The tournament's time zone changed since this preview. "
                    "Please upload the file again."
                )
            )

        def ask_again(error):
            # The stash stays, so ticking the box and retrying works.
            return render(
                request,
                "referee/import_preview.html",
                _preview_context(
                    self,
                    stash["preview_rows"],
                    stash["summary"],
                    preview_id=stash["preview_id"],
                    affiliation_conflicts=stash.get("affiliation_conflicts", []),
                    team_conflicts=stash.get("team_conflicts", []),
                    unlinks=stash.get("unlinks", []),
                    confirm_error=error,
                ),
            )

        if stash["summary"]["update"] and request.POST.get("confirm_overwrite") != "on":
            return ask_again(_("Please confirm the overwrite before importing."))
        unassigns = stash.get("affiliation_conflicts") or stash.get("team_conflicts")
        if unassigns and request.POST.get("confirm_unassign") != "on":
            return ask_again(_("Please confirm the unassignments before importing."))

        # Popped before any work: every outcome (success or failure) consumes the stash.
        request.session.pop(key)
        # Role mails wait for the commit: a later row can still abort the whole import.
        self.outbox = []
        try:
            with import_context("referee_csv"), transaction.atomic():
                self.apply(
                    stash["rows"],
                    set(stash["columns"]),
                    confirm_unlink=request.POST.get("confirm_unlink") == "on",
                )
        except ImportNeedsConfirmation as exc:
            return self.fail(
                _(
                    "Import refused: %(reason)s Upload the file again and tick the box to "
                    "unassign them. No rows were committed."
                )
                % {"reason": exc}
            )
        except _ImportAborted as exc:
            return self.fail(
                _("Import aborted: %(reason)s No rows were committed.") % {"reason": exc}
            )
        except IntegrityError:
            return self.fail(
                _(
                    "Import failed: a league, team or referee changed after the preview. "
                    "No rows were committed. Please re-upload your file."
                )
            )
        send_outbox(self.outbox)

        summary = stash["summary"]
        self.log_success(summary)
        text = (
            _(
                "Import complete: %(create)s created, %(update)s overwritten, "
                "%(unchanged)s unchanged."
            )
            if summary.get("unchanged")
            else _("Import complete: %(create)s created, %(update)s overwritten.")
        )
        messages.success(request, text % summary)
        return redirect(self.url("tournament:referee_list"))

    def apply(self, rows, columns, *, confirm_unlink=False):
        # The preview's role ticks; a post without them (an older page) keeps the default.
        post = self.request.POST
        self.posted_roles = post.getlist("grant_roles") if post.get("grant_roles_shown") else None
        self.chosen_roles = (
            chosen_roles(self.posted_roles, self.tournament, self.request.user)
            if self.posted_roles is not None
            else None
        )
        # Unchanged rows matched the referee as it was at preview: nothing to write.
        rows = [row for row in rows if row["action"] in ("create", "update")]
        # Serialise concurrent confirms on this tournament, then re-check everything
        # that could have changed since the preview before writing a single row,
        # starting with an archive that landed after dispatch's check.
        tournament = lock_tournament(self.tournament.pk)
        before = conflicted_assignments(tournament_id=tournament.pk, lock=True)
        self.check_windows(tournament, rows, columns)
        updates = [row for row in rows if row["action"] == "update"]
        referees = {
            referee.pk: referee
            for referee in Referee.objects.select_for_update().filter(
                tournament=self.tournament, pk__in=[row["existing_pk"] for row in updates]
            )
        }
        problems = []
        for row in updates:
            referee = referees.get(row["existing_pk"])
            if referee is None:
                raise _ImportAborted(
                    _("%(name)s was deleted after the preview.") % {"name": full_name(row["data"])}
                )
            current = current_data(referee)
            data = self.effective_data(row["data"], current, columns)
            problems.extend(assignment_problems(referee, data, current))
        if problems:
            shown = "; ".join(problems[:_MAX_PROBLEMS_SHOWN])
            more = len(problems) - _MAX_PROBLEMS_SHOWN
            if more > 0:
                shown = _("%(items)s (and %(n)s more)") % {"items": shown, "n": more}
            raise _ImportAborted(f"{shown}.")

        creates = [row for row in rows if row["action"] == "create"]
        if creates:
            taken = {
                normalize_name(f"{first} {last}")
                for first, last in Referee.objects.filter(tournament=self.tournament).values_list(
                    "person__first_name", "person__last_name"
                )
            }
            for row in creates:
                if normalize_name(full_name(row["data"])) in taken:
                    raise _ImportAborted(
                        _(
                            "%(name)s was added after the preview. "
                            "Please re-upload so it is treated as an overwrite."
                        )
                        % {"name": full_name(row["data"])}
                    )

        for row in rows:
            data = row["data"]
            referee = referees[row["existing_pk"]] if row["action"] == "update" else None
            if referee is None:
                referee = Referee(tournament=self.tournament)
            # An overwrite keeps the person's notes; everything else comes from the file.
            is_new = referee.pk is None
            person = None if is_new else referee.person
            fields = {}
            # A column the file lacks leaves that field as it is now, not as it was at preview.
            for field in ("active", "experience", "past_events", "organizations", "regions"):
                if is_new or field in columns:
                    fields[field] = data[field]
            email = data.get("login_email") or ""
            # A blank cell would unlink a linked account: only on the preview's tick.
            keeps_link = (
                not email and person is not None and person.user_id is not None
            ) and not confirm_unlink
            relink = (
                (is_new or "login_email" in columns)
                and email != (referee_email(referee) if person else "")
                and not keeps_link
            )
            account = (
                get_user_model().objects.filter(email__iexact=email).first()
                if relink and email
                else None
            )
            if relink and person and not may_move_account(self.request.user, person):
                raise _ImportAborted(
                    _(
                        "%(name)s holds roles you cannot give, so only an organizer can "
                        "change their sign-in email."
                    )
                    % {"name": person.full_name}
                )
            by_name = False
            if is_new:
                # A new referee joins the person with their e-mail or, when that matched
                # nobody, the person of their name, who keeps their name (and, without a file
                # e-mail, their e-mail and account; with one, only an e-mail-less person matches).
                kind, person, by_name = new_referee_joins(
                    self.tournament, email, account, data["first_name"], data["last_name"]
                )
            elif relink and email:
                kind, _other = referee_email_holder(
                    self.tournament, email, account, person_id=person.pk
                )
            else:
                kind = ""
            if kind:
                raise _ImportAborted(
                    _(
                        "%(email)s was given to someone else here after the preview. "
                        "Please re-upload."
                    )
                    % {"email": email}
                )
            if by_name and email and not may_move_account(self.request.user, person):
                # They would get this e-mail's account: the same gate as moving one.
                raise _ImportAborted(
                    _(
                        "%(name)s holds roles you cannot give, so only an organizer "
                        "can give them a sign-in email."
                    )
                    % {"name": person.full_name}
                )
            if is_new and person is not None and not may_move_account(self.request.user, person):
                # Joining someone makes them a referee: the same gate as moving their account.
                raise _ImportAborted(
                    _(
                        "%(name)s holds roles you cannot give, so only an organizer "
                        "can make them a referee."
                    )
                    % {"name": person.full_name}
                )
            if person is None:
                person = Person(
                    tournament=self.tournament,
                    status=Person.Status.APPROVED,
                    league_type=League.Type.SOCCER,
                )
            if not by_name:
                person.first_name, person.last_name = data["first_name"], data["last_name"]
            # Unlinking drops their review assignments: the referee form asks first.
            if relink and account is None and review_drop_warning(person):
                raise _ImportAborted(
                    _(
                        "%(name)s reviews documents with their sign-in account, "
                        "which this row would remove. Change their e-mail on the referee "
                        "form instead."
                    )
                    % {"name": person.full_name}
                )
            if relink:
                # An existing account is linked now, otherwise the person is linked at their
                # first sign-in; clearing it unlinks.
                person.email = email
            person.save()
            if relink:
                set_account(person, account)
            if is_new:
                # An existing referee wins over an old application or a decline.
                set_status(person, Person.Status.APPROVED, by=self.request.user)
                referee.person = person
            if fields.get("experience") is not None:
                fields["experience"] = Decimal(fields["experience"])
            if "experience" in fields:
                fields["experience_level"] = fields.pop("experience")
            if not is_new and "past_events" in fields and referee.past_events is not None:
                # Never overwrite a stored number blindly: the host chose in the preview.
                choice = self.request.POST.get(f"past_events_choice_{row.get('row_number')}")
                if choice != "file":
                    fields["past_events"] = referee.past_events
            changed = (
                fields if is_new else {k: v for k, v in fields.items() if getattr(referee, k) != v}
            )
            for name, value in changed.items():
                setattr(referee, name, value)
            if changed or is_new:
                referee.save()
            # An active referee holds the referee role (role ⇄ add-on).
            given = give_referee_role(referee, by=self.request.user)
            if (relink and email) or given:
                # A new sign-in email gets the chosen roles, applying once the account links;
                # one mail names them and a newly given referee role.
                grant_default_roles(
                    self.request,
                    person,
                    actor=self.request.user,
                    granted_by=self.request.user,
                    roles=self.chosen_roles if relink and email else [],
                    given=given,
                    outbox=self.outbox,
                )
            self.sync_children(referee, data, columns, is_new=is_new)
            if data.get("notify_consent") and (is_new or "notify_consent" in columns):
                self.record_notify_consent(referee)

        # Assigned referees the new organizations or regions put in conflict with a team are
        # unassigned (audited with the derived reason), only on the preview's tick.
        settle_affiliation_conflicts(
            before,
            tournament_id=tournament.pk,
            confirm_all=self.request.POST.get("confirm_unassign") == "on",
        )

    def record_notify_consent(self, referee):
        """The file's "yes": the referee agreed to schedule emails (recorded as a CSV import)."""
        email = referee_email(referee)
        if not email or optin.has_opted_out(self.tournament, email):
            # A re-import never re-activates an opt-out: the host does that on the person's page.
            return
        optin.apply_host_choice(
            self.tournament,
            email,
            notify=True,
            recorded_by=self.request.user,
            note="Agreed to receive schedule emails "  # not translated
            "(notify_consent column of the referee CSV)",
        )

    @staticmethod
    def check_windows(tournament, rows, columns):
        """Windows were checked against the dates at preview; ``objects.create()`` skips
        ``PersonAvailability.clean()``, so check them again against the locked dates."""
        if "available_windows" not in columns:
            return
        for row in rows:
            for start, end in windows_from_iso(row["data"]["windows"]):
                try:
                    check_window_in_tournament(tournament, start, end)
                except ValidationError:
                    raise _ImportAborted(
                        _(
                            "Tournament dates changed since preview; an availability window for "
                            "%(name)s is now outside them. Please re-upload."
                        )
                        % {"name": full_name(row["data"])}
                    ) from None

    @staticmethod
    def effective_data(data, current, columns):
        """``data`` with every absent column read from the locked referee, as it is now."""
        return {
            **data,
            **{key: value for key, value in current.items() if _COLUMN_OF[key] not in columns},
        }

    @staticmethod
    def sync_children(referee, data, columns, *, is_new):
        """Make each child table the file supplies match it: drop rows the file lacks, add
        the new ones, and leave identical rows alone so a re-import logs nothing."""
        if is_new or "eligible_leagues" in columns:
            _sync(
                referee.league_eligibilities.all(),
                key=lambda row: row.league_id,
                wanted=data["league_ids"],
                create=lambda league_id: RefereeLeagueEligibility.objects.create(
                    referee=referee, league_id=league_id
                ),
            )
        # Only a file with the column supplies availability: a create row of a file without it
        # may join a person who already gave windows (their application), and keeps them.
        if "available_windows" in columns:
            _sync(
                referee.person.availability.all(),
                key=lambda row: (row.starts_at, row.ends_at),
                wanted=windows_from_iso(data["windows"]),
                create=lambda window: PersonAvailability.objects.create(
                    person=referee.person, starts_at=window[0], ends_at=window[1]
                ),
            )
        if is_new or "cannot_host" in columns:
            # The in-app rule: a new conflict unassigns the referee from upcoming matches
            # of that team. Only the matches the preview listed may go.
            wanted = set(data["conflict_team_ids"])
            have = set(referee.conflicts.values_list("team_id", flat=True))
            try:
                update_conflicts(
                    referee,
                    add=wanted - have,
                    remove=have - wanted,
                    unassign=data.get("unassign_match_ids", []),
                )
            except UnassignNeedsConfirmation as exc:
                codes = ", ".join(match.code for match in exc.matches)
                raise _ImportAborted(
                    _(
                        "%(name)s is now also assigned to %(matches)s "
                        "with a team the file marks as a conflict (not shown in the preview). "
                        "Please re-upload."
                    )
                    % {"name": referee.person.full_name, "matches": codes}
                ) from None


def _sync(existing, *, key, wanted, create):
    """Delete rows of ``existing`` whose ``key`` is not ``wanted`` (and duplicates), create
    the ``wanted`` keys that have no row. Aware datetimes compare equal across zones."""
    remaining = set(wanted)
    for row in existing:
        k = key(row)
        if k in remaining:
            remaining.discard(k)
        else:
            row.delete()
    for k in dict.fromkeys(wanted):
        if k in remaining:
            create(k)

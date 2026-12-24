"""Mail compose views: compose/send to teams, the live recipients block and
one sent email's detail page."""

import html
import re
import secrets
import time

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.mail import get_connection
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.functional import cached_property
from django.views.generic import DetailView, View

from core.concurrency import Stale, posted_token_matches, token_for
from core.forms.mail import MailComposeForm, MailDirectory
from core.ids import parse_pk
from core.mail.html_text import html_to_text
from core.mail.texts import DEFAULTS, ensure_mail_texts, render_preview, saved_text_token
from core.mail.views import (
    _append_open_pixel,
    _batch_deadlines,
    _build_variables,
    _MailScopeMixin,
    _open_connection,
    _report_compose_result,
    _template_pool,
    portal_link,
    render_template,
    send_outbound_email,
    template_groups,
)
from core.models import Mailing, MailTemplate, OutboundEmail
from core.richtext import sanitize_host_html
from core.roles import Cap

CONFIRM_FIELD = "confirm_recipients"
#: Carries the localhost links the sender agreed to keep (see ``localhost_links``).
LOCALHOST_FIELD = "confirm_localhost"

_LOCALHOST_URL = re.compile(
    r"https?://(?:[^\s/?#@\"'<>]*@)?"
    r"(?:localhost|[\w.-]+\.localhost|127(?:\.\d{1,3}){3}|0\.0\.0\.0|\[::1?\])"
    r"(?![\w.-])(?::\d+)?(?:[/?#][^\s\"'<>]*)?",
    re.IGNORECASE,
)


def localhost_links(*texts) -> list[str]:
    """The links in ``texts`` (HTML or plain) that point at this computer (``localhost``,
    ``127.x.x.x``, ``0.0.0.0``, ``[::1]``): nobody who gets the mail can open them."""
    found = (
        m.group(0).rstrip(".,;:!?)")  # sentence punctuation after a link in running text
        for text in texts
        if text
        for m in _LOCALHOST_URL.finditer(html.unescape(text))
    )
    return list(dict.fromkeys(found))


def _recipients(teams, *, mentors_only) -> tuple[dict, int]:
    """``({(team pk, lower-cased address): team}, teams without a matching contact)``.

    Preserves each team's variables and portal link. Shared contacts receive one
    message for each selected team, never duplicate copies for one.
    """
    recipients = {}
    skipped = 0
    for team in teams:
        contacts = [c for c in team.contacts.all() if not mentors_only or c.kind == "mentor"]
        if not contacts:
            skipped += 1
        for contact in contacts:
            recipients[(team.pk, contact.email.lower())] = team
    return recipients, skipped


def _limit_reviews(view, rule):
    """ "Remind reviewers" names open reviews of the caller's own mail leagues only."""
    reviews = rule.get("reviews")
    if reviews:
        mine = set(view.mail_leagues().values_list("pk", flat=True))
        # No league named means all of the caller's own, never the whole tournament.
        reviews["leagues"] = [pk for pk in (reviews["leagues"] or mine) if pk in mine]


class _LocMailMixin:
    """The LOC writes to volunteers, one or many, with or without ``mail.send``: those who
    confirm beds for the local side (``core.people.accommodation.confirm_side``), so the one who
    moves a bed may tell its volunteer. Teams, referees and other accounts stay with
    ``mail.send``."""

    @cached_property
    def loc(self) -> bool:
        from core.people.accommodation import confirm_side
        from core.people.approval_models import Side

        return confirm_side(self.request.user, self.tournament, self.staff) == Side.LOCAL

    @cached_property
    def mails_teams(self) -> bool:
        """Holds ``mail.send``: the scheduled sends, drafts and the sent log are theirs."""
        return self.holds(Cap.MAIL_SEND)

    def has_required_role(self, user, tournament) -> bool:
        return super().has_required_role(user, tournament) or self.loc

    def _scope(self) -> dict:
        """What the caller may mail, stored in the rule so a scheduled send keeps to it."""
        everything = self.staff.everything
        return {
            "leagues": list(self.mail_leagues().values_list("pk", flat=True)),
            "referees": everything or "soccer" in self.mail_sports(),
            "people": everything,
            "volunteers": everything or self.loc,
        }


class DraftRefused(Exception):
    """The posted draft cannot be saved or sent any more. The message says why; ``latest_url``
    is the page that shows what became of it."""

    def __init__(self, message, latest_url):
        self.latest_url = latest_url
        super().__init__(message)


class MailComposeView(_LocMailMixin, _MailScopeMixin, View):
    """GET: team picker (plain multi-select checkboxes — Teams' filter-chip
    UI has not landed in ``templates/team/list_all.html`` yet, so there is
    no chip markup to reuse; this is the documented fallback) + template
    picker (``?template=<pk>`` prefills subject/body) + subject/body
    fields. POST sends one email per unique selected contact address. Each
    selected team keeps its own variables and portal link. A send to
    more than one team first shows a confirm page with the recipient count; the
    server re-checks that count (``CONFIRM_FIELD``) before sending. A send to
    one team's contacts needs no confirm.

    Each SMTP operation is bounded by ``EMAIL_TIMEOUT``; the whole batch by
    ``MAIL_BATCH_SECONDS`` (kept below the gunicorn worker timeout). Teams
    not reached before the deadline get no OutboundEmail row and are
    reported, so the host can resend to exactly those.
    """

    template_name = "mail/compose.html"
    confirm_template_name = "mail/compose_confirm.html"

    ACTIONS = {
        "send_now": "Send now",
        "send_fixed": "Send to these recipients at",
        "send_rule": "Send to everyone who matches at",
        "save_draft": "Save as draft",
    }

    # --- who may be mailed ------------------------------------------------------------------

    def _evaluate(self, rule):
        from core.mail.recipients import evaluate

        return evaluate({"scope": self._scope(), **rule}, tournament=self.tournament)

    # --- the form's starting point ----------------------------------------------------------

    def _draft_id(self, request) -> int | None:
        """The draft the page is about; None for a new message."""
        if not self.mails_teams:  # the LOC's sends keep no draft
            return None
        return parse_pk((request.POST if request.method == "POST" else request.GET).get("draft"))

    def _draft(self, request, *, lock=False):
        draft_id = self._draft_id(request)
        if draft_id is None:
            return None
        drafts = Mailing.objects.filter(
            pk=draft_id, tournament=self.tournament, status=Mailing.Status.DRAFT
        )
        if lock:
            drafts = drafts.select_for_update()
        if not self.staff.everything:
            drafts = drafts.filter(created_by=request.user)
        return drafts.first()

    def _check_draft(self, request, draft) -> None:
        """Raise ``DraftRefused`` when the posted draft is a draft no more (it was sent, queued
        or deleted) or was saved again since the page was opened."""
        if self._draft_id(request) is None:
            return
        slug = {"slug": self.tournament.slug}
        if draft is None:
            raise DraftRefused(
                "This message is not a draft any more: it was already sent, queued or deleted. "
                "Nothing was saved or sent now.",
                reverse("tournament:mail_outgoing", kwargs=slug),
            )
        if not posted_token_matches(token_for(draft), request.POST, "draft_token"):
            compose = reverse("tournament:mail_compose", kwargs=slug)
            raise DraftRefused(str(Stale(draft)), f"{compose}?draft={draft.pk}")

    def _team_audience(self, team_ids=(), league=None) -> dict:
        """The audience of these teams (and of a league's whole team list): one teams section per
        discipline, so the shared tree can tick them."""
        from core.models import Team

        team_ids = list(team_ids)
        by_discipline: dict[str, dict] = {}
        if league is not None and not team_ids:
            by_discipline[league.league_type] = {"leagues": [league.pk], "teams": []}
        for team in Team.objects.filter(
            pk__in=team_ids, league__tournament=self.tournament
        ).select_related("league"):
            section = by_discipline.setdefault(
                team.league.league_type, {"leagues": [], "teams": []}
            )
            section["teams"].append(team.pk)
        return {
            "sections": [
                {
                    "kind": "teams",
                    "discipline": discipline,
                    "all": False,
                    "leagues": sorted(part["leagues"]),
                    "teams": sorted(part["teams"]),
                    "contacts": ["member", "mentor"],
                }
                for discipline, part in sorted(by_discipline.items())
            ]
        }

    def _purpose_initial(self, request, purpose):
        """``?purpose=handin_reminder&league=<pk>[&teams=<pk>...]``: the tournament's saved text
        of that purpose, to the league's teams (or only the listed ones). A reminder to a whole
        league starts on "still has to hand in"; one to listed teams reaches exactly those."""
        text = ensure_mail_texts(self.tournament)[purpose]
        league = self.tournament.leagues.filter(pk=parse_pk(request.GET.get("league")) or 0).first()
        wanted = {pk for v in request.GET.getlist("teams") if (pk := parse_pk(v)) is not None}
        reminder = purpose == MailTemplate.Purpose.HANDIN_REMINDER and not wanted
        return {
            "subject": text.subject,
            "html_body": text.html_body,
            "purpose": purpose,
            "audience": self._team_audience(sorted(wanted), league),
            "handin": "missing" if reminder else "any",
        }

    def _reviewers_initial(self, request):
        """``?reviewers=<user pk,...>[&league=<pk>...][&item=<document name>]``: the reminder to
        reviewers with unfinished reviews. Only a listed user who still owes a review in the
        league/document scope is addressed; the text lists each one's own open reviews."""
        from core import audience as aud
        from core.mail.texts import REVIEWER_REMINDER
        from documents.submissions import pending_reviewers

        listed = {
            pk
            for raw in request.GET.getlist("reviewers")
            for v in raw.split(",")
            if (pk := parse_pk(v)) is not None
        }
        leagues = self.mail_leagues()
        league_ids = [pk for v in request.GET.getlist("league") if (pk := parse_pk(v)) is not None]
        if league_ids:
            leagues = leagues.filter(pk__in=league_ids)
        scope_ids = list(leagues.values_list("pk", flat=True))
        item = request.GET.get("item") or ""
        owing = {
            user.pk
            for user in pending_reviewers(self.tournament, list(leagues), item=item or None)
            if user.pk in listed
        }
        audience = aud.empty()
        audience["people"] = sorted(owing)
        subject, html_body = REVIEWER_REMINDER
        return {
            "subject": subject,
            "html_body": html_body,
            "audience": audience,
            "handin": "any",
            "reviews": {"leagues": scope_ids, "item": item},
        }

    def _bed_moved_initial(self, request):
        """``?bed_moved=<bed request pk>&was=<block pk>``: after the LOC moved a bed to another
        block with the same nights (no e-mail goes out for it), a message to that volunteer
        saying where it was and is now. Only those who may mail volunteers get it."""
        from core import audience as aud
        from core.people.accommodation_change import moved_message

        found = self.loc and moved_message(
            self.tournament, parse_pk(request.GET["bed_moved"]), parse_pk(request.GET.get("was"))
        )
        if not found:
            return {}
        bed, subject, html_body = found
        audience = aud.empty()
        audience["sections"] = [
            {"kind": "volunteers", "discipline": None, "all": False, "people": [bed.person_id]}
        ]
        return {"subject": subject, "html_body": html_body, "audience": audience, "handin": "any"}

    def _initial(self, request):
        draft = self._draft(request)
        if draft is not None:  # Drafts -> Open: the editor, filled in from the saved row
            rule = dict(draft.recipient_rule or {})
            team_ids = sorted({r["team_id"] for r in draft.fixed_recipients if r.get("team_id")})
            if rule.get("audience") is None:
                rule = {"audience": self._team_audience(team_ids), "handin": "any", "items": []}
            return {
                "subject": draft.subject,
                "html_body": draft.html_body,
                "plain_body": draft.plain_body,
                "teams": list(
                    self.mail_teams().filter(pk__in=team_ids).values_list("pk", flat=True)
                ),
                "purpose": draft.purpose,
                "audience": rule.get("audience") or {},
                "handin": rule.get("handin") or "any",
                "items": rule.get("items") or [],
                "excluded": rule.get("excluded") or [],
                "reviews": rule.get("reviews"),
            }
        if request.GET.getlist("reviewers"):
            return self._reviewers_initial(request)
        if request.GET.get("bed_moved"):
            return self._bed_moved_initial(request)
        if request.GET.get("purpose") in DEFAULTS:
            return self._purpose_initial(request, request.GET["purpose"])
        if request.GET.getlist("teams"):
            # ``?teams=``: the hand-in filter page's "Mail the selected teams".
            wanted = sorted(
                pk for v in request.GET.getlist("teams") if (pk := parse_pk(v)) is not None
            )
            return {"audience": self._team_audience(wanted), "handin": "any"}
        template_id = request.GET.get("template")
        if not template_id:
            return {}
        template = _template_pool(self.tournament).filter(pk=parse_pk(template_id) or 0).first()
        if template is None:
            return {}
        return {
            "subject": template.subject,
            "html_body": template.html_body,
            # Only a text composed by hand names its purpose: a volunteer text is sent by the
            # application flow, so mail composed from it is ordinary mail.
            "purpose": template.purpose if template.purpose in DEFAULTS else "",
        }

    def _context(self, form, *, initial=None, draft=None):
        import json

        from documents.submissions import document_names

        initial = initial if initial is not None else {}
        if not self.tournament.is_archived:
            ensure_mail_texts(self.tournament)  # the saved texts are always in the picker
        groups = template_groups(self.tournament, purposes=DEFAULTS)
        rule = {
            "audience": initial.get("audience") or {},
            "handin": initial.get("handin") or "any",
            "items": initial.get("items") or [],
            "excluded": initial.get("excluded") or [],
        }
        return {
            "tournament": self.tournament,
            "form": form,
            "template_groups": groups,
            "template_choices": [
                ("", "None"),
                *((g["label"], [(t.pk, t.name) for t in g["templates"]]) for g in groups),
            ],
            "templates_json": json.dumps(
                {
                    str(t.pk): {
                        "subject": t.subject,
                        "html_body": t.html_body,
                        "purpose": t.purpose,
                        "name": t.name,
                        "token": saved_text_token(t) if t.purpose else "",
                    }
                    for g in groups
                    for t in g["templates"]
                }
            ),
            "rule_json": json.dumps(rule),
            "review_scope": initial.get("reviews"),
            "handin_items": document_names(self.tournament),
            "handin": rule["handin"],
            "handin_checked": rule["items"],
            "draft": draft,
            # After an error the posted draft and its first token stay, so the next save is
            # judged against them.
            "draft_id": self.request.POST.get("draft", draft.pk if draft else ""),
            "draft_token": self.request.POST.get("draft_token", token_for(draft) if draft else ""),
            "draft_saved_by": (
                draft.created_by.get_full_name() or draft.created_by.email
                if draft is not None and draft.created_by
                else ""
            ),
            "tz_name": self.tournament.timezone,
            "actions": self.ACTIONS,
            "mails_teams": self.mails_teams,
            "send_at_fixed": initial.get("send_at_fixed") or "",
            "send_at_rule": initial.get("send_at_rule") or "",
        }

    def _all_teams(self) -> dict:
        """A new message's audience: every team the caller may mail, one whole teams heading
        per discipline, so one message reaches all teams across leagues; the tree's league rows
        untick a league group."""
        from core import audience as aud

        audience = aud.empty()
        audience["sections"] = [
            {
                "kind": "teams",
                "discipline": discipline,
                "all": True,
                "leagues": [],
                "teams": [],
                "contacts": list(aud.DEFAULT_CONTACTS),
            }
            for discipline in sorted(MailDirectory(self.tournament, self._scope()).by_discipline)
        ]
        return audience

    def get(self, request, *args, **kwargs):
        initial = self._initial(request)
        if "audience" not in initial:  # a new message (also one started from a template)
            initial["audience"] = self._all_teams()
        form = MailComposeForm(
            teams=self.mail_teams(),
            tournament=self.tournament,
            scope=self._scope(),
            initial={
                k: v
                for k, v in initial.items()
                if k in ("subject", "html_body", "plain_body", "teams", "purpose", "audience")
            },
        )
        return render(
            request,
            self.template_name,
            self._context(form, initial=initial, draft=self._draft(request)),
        )

    # --- sending ----------------------------------------------------------------------------

    def _confirm_context(self, form, action, count, result, text):
        resent = [
            (key, values)
            for key, values in self.request.POST.lists()
            if key not in ("csrfmiddlewaretoken", CONFIRM_FIELD)
        ]
        first_team = result["teams"][0] if result["teams"] else None
        return {
            "tournament": self.tournament,
            "form": form,
            "action_label": self.ACTIONS[action],
            "action_text": text,
            "teams": result["teams"],
            "others": result["others"],
            "recipient_count": count,
            "address_count": len({e["email"].lower() for e in result["rows"]}),
            "sample": render_preview(
                self.tournament,
                form.cleaned_data["subject"],
                form.cleaned_data["html_body"],
                form.cleaned_data["plain_body"],
                team=first_team,
            ),
            "skipped": result["skipped"],
            "confirm_field": CONFIRM_FIELD,
            "hidden_fields": [(key, value) for key, values in resent for value in values],
        }

    def _resolve(self, request, form):
        """``(rule, result)``: the people the posted form reaches. ``result`` has ``rows``
        (``{"email", "team_id"}``), ``teams`` (the teams reached), ``others`` (how many addresses
        are not a team's), ``skipped`` (teams without a contact) and ``recipients``
        (``{(team pk, address): team}`` for the teams)."""
        from core.mail.recipients import rule_from_post

        if "audience" in request.POST or "teams_shown" in request.POST:
            rule = rule_from_post(request.POST, self.tournament)
            _limit_reviews(self, rule)
            rule["scope"] = self._scope()
            shown = request.POST.get("teams_shown") and True
            if shown:
                ticked = {t.pk for t in form.cleaned_data["teams"]}
                matching = self._evaluate(rule)
                rule["excluded"] = [h.team.pk for h in matching.teams if h.team.pk not in ticked]
            found = self._evaluate(rule)
            teams = {h.team.pk: h.team for h in found.teams}
            recipients = {}
            for hit in found.teams:
                for kind, email in hit.contacts:
                    if kind == "mentor" or not form.cleaned_data["mentors_only"]:
                        recipients[(hit.team.pk, email)] = hit.team
            rows = [{"email": email, "team_id": pk} for (pk, email) in recipients] + [
                row for row in found.addresses() if row["team_id"] is None
            ]
            return rule, {
                "rows": rows,
                "teams": list(teams.values()),
                "others": sum(1 for r in rows if r["team_id"] is None),
                "skipped": len(found.skipped_teams),
                "recipients": recipients,
                "other_emails": [r["email"] for r in rows if r["team_id"] is None],
            }
        teams = list(form.cleaned_data["teams"])
        recipients, skipped = _recipients(teams, mentors_only=form.cleaned_data["mentors_only"])
        return None, {
            "rows": [{"email": e, "team_id": pk} for (pk, e) in recipients],
            "teams": teams,
            "others": 0,
            "skipped": skipped,
            "recipients": recipients,
            "other_emails": [],
        }

    def _send_at(self, request, action):
        """The aware time of a "send at" button, or ``None`` when it is missing or not ahead."""
        from datetime import datetime

        from django.utils import timezone

        from core.models import tournament_tz

        raw = (
            request.POST.get("send_at_fixed" if action == "send_fixed" else "send_at_rule") or ""
        ).strip()
        for fmt in ("%Y-%m-%dT%H:%M", "%Y-%m-%d %H:%M"):
            try:
                when = datetime.strptime(raw, fmt).replace(tzinfo=tournament_tz(self.tournament))
            except ValueError:
                continue
            return when if when > timezone.now() else None
        return None

    def _rerender(self, request, form, status=400, **extra):
        from core.mail.recipients import rule_from_post

        excluded = []
        if request.POST.get("teams_shown"):
            # The teams unticked in the recipients block stay unticked. Only the teams the posted
            # rule matched were shown there: one the filter left out was not unticked, so it
            # comes back ticked when the filter widens.
            ticked = {pk for v in request.POST.getlist("teams") if (pk := parse_pk(v)) is not None}
            rule = rule_from_post(request.POST, self.tournament)
            _limit_reviews(self, rule)
            excluded = [h.team.pk for h in self._evaluate(rule).teams if h.team.pk not in ticked]
        return render(
            request,
            self.template_name,
            {
                **self._context(
                    form,
                    initial={
                        "audience": rule_from_post(request.POST, self.tournament)["audience"],
                        "handin": request.POST.get("handin") or "any",
                        "items": request.POST.getlist("items"),
                        "excluded": excluded,
                        "reviews": rule_from_post(request.POST).get("reviews"),
                        "send_at_fixed": request.POST.get("send_at_fixed", "").strip(),
                        "send_at_rule": request.POST.get("send_at_rule", "").strip(),
                    },
                    draft=self._draft(request),
                ),
                **extra,
            },
            status=status,
        )

    def _localhost_question(self, request, form, action, links):
        """The compose screen again with the red question about ``links``, unless the post
        already agreed to exactly these links (a changed text asks again)."""
        if not links or request.POST.get(LOCALHOST_FIELD) == " ".join(links):
            return None
        return self._rerender(
            request,
            form,
            status=200,
            localhost_links=links,
            localhost_agreed=" ".join(links),
            localhost_field=LOCALHOST_FIELD,
            localhost_action=action,
            localhost_verb="Save" if action == "save_draft" else "Send",
        )

    def post(self, request, *args, **kwargs):
        form = MailComposeForm(
            request.POST,
            teams=self.mail_teams(),
            tournament=self.tournament,
            scope=self._scope(),
        )
        try:
            self._check_draft(request, self._draft(request))
            return self._handle(request, form)
        except DraftRefused as exc:
            form.add_error(None, str(exc))
            return self._rerender(request, form, status=409, stale=True, latest_url=exc.latest_url)

    def _handle(self, request, form):
        if not form.is_valid():
            return self._rerender(request, form)
        action = request.POST.get("action") or "send_now"
        if action not in self.ACTIONS:
            action = "send_now"
        if action != "send_now" and not self.mails_teams:
            raise PermissionDenied("You can send a message now, not schedule it or save a draft.")

        subject_raw = form.cleaned_data["subject"]
        html_raw = sanitize_host_html(form.cleaned_data["html_body"])
        plain_override = form.cleaned_data["plain_body"]
        plain_raw = plain_override or html_to_text(html_raw)
        rule, found = self._resolve(request, form)
        links = localhost_links(html_raw, plain_override)

        if action == "save_draft":
            if asked := self._localhost_question(request, form, action, links):
                return asked
            # A draft keeps the override as typed: blank stays blank, so the plain text is
            # derived again from whatever the HTML says when it is sent.
            return self._save_draft(
                request, rule, found, subject_raw, html_raw, plain_override, form
            )

        if not found["rows"]:
            form.add_error(None, "Nobody would get this message: pick who it is for first.")
            return self._rerender(request, form)
        when = None
        if action in ("send_fixed", "send_rule"):
            when = self._send_at(request, action)
            if when is None:
                form.add_error(None, "Give a time in the future for the scheduled send.")
                return self._rerender(request, form)
        if asked := self._localhost_question(request, form, action, links):
            return asked

        # Mass mail: more than one team's worth of recipients, any scheduled send, or anyone
        # who is not a team needs an explicit confirm. The count is recomputed here and must
        # match what the confirm page showed, so a stale confirmation is shown again.
        count = len(found["rows"])
        needs_confirm = len(found["teams"]) > 1 or found["others"] or when is not None
        if needs_confirm and request.POST.get(CONFIRM_FIELD) != str(count):
            from core.mail.recipients import describe

            if when is not None:
                local = when.astimezone(tournament_tz_of(self.tournament))
                where = f"{local:%a} {local.day} {local:%b %H:%M %Z}"
                text = (
                    f"Queued for {where}: {describe(rule, self.tournament)}. The list is worked out again at that time."
                    if action == "send_rule"
                    else f"Queued for {where}: these {count} recipients. The list is fixed now."
                )
            else:
                text = f"Send now to {len(found['teams'])} teams ({count} addresses)."
            return render(
                request,
                self.confirm_template_name,
                self._confirm_context(form, action, count, found, text),
            )

        fixed = action != "send_rule"
        mailing = self._store(
            request,
            subject=subject_raw,
            html_body=html_raw,
            plain_body=plain_raw,
            purpose=form.cleaned_data.get("purpose") or "",
            recipient_rule=rule or {},
            fixed=fixed,
            fixed_recipients=found["rows"] if fixed else [],
            send_at=when,
            status=Mailing.Status.SENDING if when is None else Mailing.Status.SCHEDULED,
        )
        if when is not None:
            local = when.astimezone(tournament_tz_of(self.tournament))
            messages.success(
                request,
                f"Queued for {local:%a} {local.day} {local:%b %H:%M %Z}. See Outgoing messages.",
            )
            return redirect("tournament:mail_outgoing", slug=self.tournament.slug)
        sent, errors, unsent = self._deliver(
            request, mailing, found, form, subject_raw, html_raw, plain_raw
        )
        mailing.status = Mailing.Status.SENT
        mailing.save(update_fields=["status", "updated_at"])
        _report_compose_result(
            request, sent=sent, errors=errors, skipped=found["skipped"], unsent=unsent
        )
        if not self.mails_teams:  # the LOC's volunteers: Outgoing messages is not theirs
            return redirect(request.path)
        return redirect("tournament:mail_outgoing", slug=self.tournament.slug)

    def _store(self, request, **values) -> Mailing:
        """Save the message with ``values``: the draft being edited is the row that is sent or
        queued (it leaves Drafts), else a new one. The draft is read again under its row lock,
        so of two posts of one draft only the first sends it (``DraftRefused``)."""
        with transaction.atomic():
            draft = self._draft(request, lock=True)
            self._check_draft(request, draft)
            mailing = draft or Mailing(
                tournament=self.tournament,
                created_by=request.user if request.user.is_authenticated else None,
            )
            for name, value in values.items():
                setattr(mailing, name, value)
            mailing.save()
        return mailing

    def _save_draft(self, request, rule, found, subject_raw, html_raw, plain_raw, form):
        self._store(
            request,
            subject=subject_raw,
            html_body=html_raw,
            plain_body=plain_raw,
            purpose=form.cleaned_data.get("purpose") or "",
            recipient_rule=rule or {},
            fixed=rule is None,
            fixed_recipients=found["rows"] if rule is None else [],
            send_at=None,
            status=Mailing.Status.DRAFT,
        )
        count = Mailing.objects.filter(
            tournament=self.tournament, status=Mailing.Status.DRAFT
        ).count()
        messages.success(request, f"Saved to Drafts ({count}).")
        return redirect("tournament:mail_drafts", slug=self.tournament.slug)

    def _deliver(self, request, mailing, found, form, subject_raw, html_raw, plain_raw):
        sent = errors = unsent = 0
        deadline = time.monotonic() + settings.MAIL_BATCH_SECONDS
        connection = get_connection()
        _open_connection(connection)
        try:
            from core.mail.recipients import open_reviews

            reviews = open_reviews(mailing.recipient_rule, self.tournament)
            deadlines = _batch_deadlines(
                found["recipients"].values(), self.tournament, (subject_raw, html_raw, plain_raw)
            )
            for (_team_pk, email), team in found["recipients"].items():
                if time.monotonic() >= deadline:
                    unsent += 1
                    continue
                tracking_token = secrets.token_urlsafe(32)
                variables = _build_variables(
                    team,
                    self.tournament,
                    reviews.get(email.lower(), ""),
                    (subject_raw, html_raw, plain_raw),
                    deadlines,
                )
                portal_value, click_map = portal_link(
                    team,
                    tracking_token,
                    (subject_raw, html_raw, plain_raw),
                    request.build_absolute_uri,
                )
                variables["portal_url"] = portal_value
                outbound = self._queue_row(
                    request,
                    mailing,
                    form,
                    email,
                    tracking_token,
                    variables,
                    click_map,
                    subject_raw,
                    html_raw,
                    plain_raw,
                    team=team,
                )
                send_outbound_email(outbound, connection=connection)
                if outbound.status == OutboundEmail.Status.ERROR:
                    errors += 1
                else:
                    sent += 1
            for email in dict.fromkeys(found["other_emails"]):
                if time.monotonic() >= deadline:
                    unsent += 1
                    continue
                tracking_token = secrets.token_urlsafe(32)
                variables = {
                    "team_name": "",
                    "team_id": "",
                    "tournament_name": self.tournament.name,
                    "league_name": "",
                    "deadline": "",
                    "portal_url": "",
                    "open_reviews": reviews.get(email.lower(), ""),
                }
                outbound = self._queue_row(
                    request,
                    mailing,
                    form,
                    email,
                    tracking_token,
                    variables,
                    {},
                    subject_raw,
                    html_raw,
                    plain_raw,
                    team=None,
                )
                send_outbound_email(outbound, connection=connection)
                if outbound.status == OutboundEmail.Status.ERROR:
                    errors += 1
                else:
                    sent += 1
        finally:
            connection.close()
        return sent, errors, unsent

    def _queue_row(
        self,
        request,
        mailing,
        form,
        email,
        tracking_token,
        variables,
        click_map,
        subject_raw,
        html_raw,
        plain_raw,
        *,
        team,
    ):
        outbound = OutboundEmail.objects.create(
            tournament=self.tournament,
            mailing=mailing,
            team=team,
            sport=team.league.league_type if team is not None else "",
            team_name=team.name if team is not None else "",
            tracking_token=tracking_token,
            to_email=email,
            subject=render_template(subject_raw, variables),
            html_body=_append_open_pixel(
                render_template(html_raw, variables, html=True), request, tracking_token
            ),
            plain_body=render_template(plain_raw, variables),
            status=OutboundEmail.Status.QUEUED,
            click_map=click_map,
            kind=form.cleaned_data["purpose"] or OutboundEmail.Kind.COMPOSE,
        )
        outbound.record_event("queued")
        return outbound


def tournament_tz_of(tournament):
    from core.models import tournament_tz

    return tournament_tz(tournament)


class MailRecipientsView(_LocMailMixin, _MailScopeMixin, View):
    """POST the compose form's who-fields: the recipients block (the matching teams with their
    missing items, a line for the other sections) as an HTML fragment. Nothing is saved."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        from core.mail.recipients import evaluate, rule_from_post

        rule = rule_from_post(request.POST, self.tournament)
        _limit_reviews(self, rule)
        excluded = {pk for v in request.POST.getlist("excluded") if (pk := parse_pk(v)) is not None}
        found = evaluate({**rule, "scope": self._scope()}, tournament=self.tournament)
        mentors_only = bool(request.POST.get("mentors_only"))
        rows = []
        for hit in found.teams:
            kinds = [e for k, e in hit.contacts if k == "mentor" or not mentors_only]
            rows.append(
                {
                    "team": hit.team,
                    "missing": hit.missing,
                    "members": sum(1 for k, _ in hit.contacts if k == "member"),
                    "mentors": sum(1 for k, _ in hit.contacts if k == "mentor"),
                    "addresses": len(kinds),
                    "included": hit.team.pk not in excluded,
                }
            )
        included = [r for r in rows if r["included"]]
        other = []
        if found.referees:
            other.append(f"Referees ({len(found.referees)})")
        if found.volunteers:
            other.append(f"Volunteers ({len(found.volunteers)})")
        other += [u["name"] for u in found.users if u["name"]]
        return render(
            request,
            "mail/_compose_recipients.html",
            {
                "rows": rows,
                "match_count": len(rows),
                "address_count": sum(r["addresses"] for r in included)
                + len(found.referees)
                + len(found.volunteers)
                + len(found.users),
                "unticked": len(rows) - len(included),
                "other": other,
                "show_handin": rule["handin"] != "any",
            },
        )


class MailDetailView(_MailScopeMixin, DetailView):
    """One email's rendered ``html_body``/``plain_body`` + its event log."""

    model = OutboundEmail
    template_name = "mail/detail.html"
    context_object_name = "email"

    def get_queryset(self):
        return self.detail_emails().select_related("team")

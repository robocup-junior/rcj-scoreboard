"""Mail compose views: compose/send to teams, the live recipients block and
one sent email's detail page."""

import html
import json
import re
import time
from datetime import datetime

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.mail import get_connection
from django.db import transaction
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.functional import cached_property
from django.views.generic import DetailView, View

from core.audience import DEFAULT_CONTACTS, Audience, Section
from core.concurrency import Stale, posted_token_matches, token_for
from core.forms.mail import MailComposeForm, MailDirectory
from core.ids import parse_pk, parse_pks
from core.mail.html_text import html_to_text
from core.mail.recipients import describe, evaluate, rule_from_post
from core.mail.sending import open_connection, queue_mailing, send_outbound_email
from core.mail.texts import (
    DEFAULTS,
    REVIEWER_REMINDER,
    ensure_texts,
    render_preview,
    saved_text_token,
    template_groups,
    template_pool,
)
from core.mail.views import _MailScopeMixin
from core.models import Mailing, MailTemplate, OutboundEmail, Team, tournament_tz
from core.notifications.message import fmt_when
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


def _report_compose_result(request, *, sent, errors, skipped, unsent) -> None:
    if sent:
        messages.success(request, f"Sent {sent} email(s).")
    if errors:
        messages.error(
            request, f"{errors} email(s) failed to send — see the outgoing messages for details."
        )
    if skipped:
        messages.warning(
            request, f"Skipped {skipped} team(s) with no matching contact email on file."
        )
    if unsent:
        messages.error(
            request,
            f"Stopped after {settings.MAIL_BATCH_SECONDS} s: {unsent} recipient(s) were not emailed. "
            "Check the outgoing messages and send again to the remaining teams.",
        )
    if not (sent or errors or skipped or unsent):
        messages.warning(request, "No recipients selected.")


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

    def has_required_role(self) -> bool:
        return super().has_required_role() or self.loc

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
    """Compose a message and send it now, queue it or keep it as a draft.

    One e-mail goes to each address per selected team, with that team's own variables and portal
    link. A send that reaches more than one team, anyone who is not a team, or a later time first
    shows a confirm page with the recipient count; the server checks that count again
    (``CONFIRM_FIELD``) before it sends.

    "Send now" sends within the request: each message is bounded by ``EMAIL_TIMEOUT`` and the
    batch by ``MAIL_BATCH_SECONDS`` (kept below the gunicorn worker timeout). Recipients not
    reached before the deadline get no ``OutboundEmail`` row and are reported, so the host can
    send to exactly those.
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
        return evaluate({"scope": self._scope(), **rule}, self.tournament)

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
        text = ensure_texts(self.tournament, DEFAULTS)[purpose]
        league = self.tournament.leagues.filter(pk=parse_pk(request.GET.get("league")) or 0).first()
        wanted = set(parse_pks(request.GET.getlist("teams")))
        reminder = purpose == MailTemplate.Purpose.HANDIN_REMINDER and not wanted
        return {
            "subject": text.subject,
            "html_body": text.html_body,
            "purpose": purpose,
            "audience": self._team_audience(wanted, league),
            "handin": "missing" if reminder else "any",
        }

    def _reviewers_initial(self, request):
        """``?reviewers=<user pk,...>[&league=<pk>...][&item=<document name>]``: the reminder to
        reviewers with unfinished reviews. Only a listed user who still owes a review in the
        league/document scope is addressed; the text lists each one's own open reviews."""
        from documents.submissions import pending_reviewers

        listed = parse_pks(v for raw in request.GET.getlist("reviewers") for v in raw.split(","))
        leagues = self.mail_leagues()
        if league_ids := parse_pks(request.GET.getlist("league")):
            leagues = leagues.filter(pk__in=league_ids)
        scope_ids = list(leagues.values_list("pk", flat=True))
        item = request.GET.get("item") or ""
        owing = {
            user.pk
            for user in pending_reviewers(self.tournament, list(leagues), item=item or None)
            if user.pk in listed
        }
        audience = Audience(people=tuple(sorted(owing))).to_json()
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
        from core.people.accommodation_decisions import moved_message

        found = self.loc and moved_message(
            self.tournament, parse_pk(request.GET["bed_moved"]), parse_pk(request.GET.get("was"))
        )
        if not found:
            return {}
        bed, subject, html_body = found
        person = Section("volunteers", None, people=(bed.person_id,))
        audience = Audience(sections=(person,)).to_json()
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
            wanted = parse_pks(request.GET.getlist("teams"))
            return {"audience": self._team_audience(wanted), "handin": "any"}
        template_id = request.GET.get("template")
        if not template_id:
            return {}
        template = template_pool(self.tournament).filter(pk=parse_pk(template_id) or 0).first()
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
        from documents.submissions import document_names

        initial = initial if initial is not None else {}
        ensure_texts(self.tournament, DEFAULTS)  # the saved texts are always in the picker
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
        sections = tuple(
            Section("teams", d, all=True, leagues=(), teams=(), contacts=DEFAULT_CONTACTS)
            for d in sorted(MailDirectory(self.tournament, self._scope()).by_discipline)
        )
        return Audience(sections=sections).to_json()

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
                if k in ("subject", "html_body", "plain_body", "teams", "purpose")
            }
            | {"audience": Audience.from_json(initial["audience"])},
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
        """``(rule, found)``: the people the posted form reaches. ``found`` has ``rows``
        (``{"email", "team_id"}``, one per team and address), ``teams`` (the teams reached),
        ``others`` (how many addresses are not a team's) and ``skipped`` (teams without a
        matching contact)."""
        mentors_only = form.cleaned_data["mentors_only"]
        if "audience" not in request.POST and "teams_shown" not in request.POST:
            rule, teams, others = None, list(form.cleaned_data["teams"]), []
            contacts = {
                team.pk: [
                    c.email.lower()
                    for c in team.contacts.all()
                    if c.kind == "mentor" or not mentors_only
                ]
                for team in teams
            }
            skipped = sum(not emails for emails in contacts.values())
        else:
            rule = {**self._posted_rule(request), "scope": self._scope()}
            if request.POST.get("teams_shown"):
                ticked = {t.pk for t in form.cleaned_data["teams"]}
                rule["excluded"] = self._unticked(rule, ticked)
            found = self._evaluate(rule)
            teams = [hit.team for hit in found.teams]
            others = [row for row in found.addresses() if row["team_id"] is None]
            contacts = {
                hit.team.pk: [e for kind, e in hit.contacts if kind == "mentor" or not mentors_only]
                for hit in found.teams
            }
            skipped = len(found.skipped_teams)
        rows = [
            {"email": email, "team_id": pk}
            for pk, emails in contacts.items()
            for email in dict.fromkeys(emails)
        ]
        return rule, {
            "rows": rows + others,
            "teams": teams,
            "others": len(others),
            "skipped": skipped,
        }

    def _posted_rule(self, request) -> dict:
        rule = rule_from_post(request.POST, self.tournament)
        _limit_reviews(self, rule)
        return rule

    def _unticked(self, rule, ticked) -> list[int]:
        """The teams ``rule`` matches that were unticked in the recipients block. Only those were
        shown there: a team the filter left out was not unticked, so it comes back ticked when
        the filter widens."""
        return [hit.team.pk for hit in self._evaluate(rule).teams if hit.team.pk not in ticked]

    def _send_at(self, request, action):
        """The aware time of a "send at" button, or ``None`` when it is missing or not ahead."""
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
        rule = self._posted_rule(request)
        excluded = []
        if request.POST.get("teams_shown"):
            ticked = set(parse_pks(request.POST.getlist("teams")))
            excluded = self._unticked(rule, ticked)
        return render(
            request,
            self.template_name,
            {
                **self._context(
                    form,
                    initial={
                        "audience": rule["audience"],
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
            if when is not None:
                where = fmt_when(when, tournament_tz(self.tournament))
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
            where = fmt_when(when, tournament_tz(self.tournament))
            messages.success(request, f"Queued for {where}. See Outgoing messages.")
            return redirect("tournament:mail_outgoing", slug=self.tournament.slug)
        sent, errors, unsent = self._deliver(request, mailing, found["rows"])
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

    def _deliver(self, request, mailing, recipients) -> tuple[int, int, int]:
        """Send ``mailing`` now, until the batch deadline: ``(sent, failed, not reached)``."""
        sent = errors = 0
        deadline = time.monotonic() + settings.MAIL_BATCH_SECONDS
        connection = get_connection()
        open_connection(connection)
        try:
            rows = queue_mailing(mailing, recipients, request.build_absolute_uri)
            while time.monotonic() < deadline and (row := next(rows, None)):
                send_outbound_email(row, connection=connection)
                if row.status == OutboundEmail.Status.ERROR:
                    errors += 1
                else:
                    sent += 1
        finally:
            connection.close()
        return sent, errors, len(recipients) - sent - errors


class MailRecipientsView(_LocMailMixin, _MailScopeMixin, View):
    """POST the compose form's who-fields: the recipients block (the matching teams with their
    missing items, a line for the other sections) as an HTML fragment. Nothing is saved."""

    http_method_names = ["post", "options"]

    def post(self, request, *args, **kwargs):
        rule = rule_from_post(request.POST, self.tournament)
        _limit_reviews(self, rule)
        excluded = set(parse_pks(request.POST.getlist("excluded")))
        found = evaluate({**rule, "scope": self._scope()}, self.tournament)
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
        return self.mail_emails().select_related("team")

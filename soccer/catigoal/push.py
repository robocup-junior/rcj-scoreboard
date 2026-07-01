"""Push locally-entered results back to CatiGoal (issue #100).

Selects the tournament's played results that originated from a CatiGoal import
(so we know their ``match_number``) and sends each to CatiGoal's authenticated
webapp via :class:`~soccer.catigoal.write_client.CatigoalSession`.

Safe by default: ``dry_run=True`` builds and reports the payloads without any
network write and needs no session. A real push requires ``dry_run=False`` and
an authenticated session.

Scope: only ``completed``, non-bye matches with both goals set and a CatiGoal
``number`` are pushed — those are the results this app owns and CatiGoal is
missing. Byes (CatiGoal originates them), forfeits/withdrawals (different shape),
scheduled/cancelled rows, and any hand-built non-CatiGoal match are skipped and
reported so nothing is pushed silently.
"""

from dataclasses import dataclass, field

from soccer.models import Match

from .client import CatigoalError
from .write_client import build_match_update_payload


@dataclass
class PushItem:
    match_id: int
    code: str
    number: int
    payload: dict
    ok: bool = False
    error: str = ""


@dataclass
class PushReport:
    dry_run: bool
    pushed: list = field(default_factory=list)  # PushItem, ok
    failed: list = field(default_factory=list)  # PushItem, not ok
    skipped: int = 0  # matches considered but not eligible

    def summary(self):
        return {
            "dry_run": self.dry_run,
            "eligible": len(self.pushed) + len(self.failed),
            "pushed": len(self.pushed),
            "failed": len(self.failed),
            "skipped": self.skipped,
        }


def _eligible_matches(tournament):
    """Completed, non-bye, CatiGoal-keyed matches with a full score."""
    return (
        Match.objects.filter(
            stage__league__tournament=tournament,
            status=Match.Status.COMPLETED,
            is_bye=False,
            home_goals__isnull=False,
            away_goals__isnull=False,
        )
        .select_related("stage__league")
        .order_by("stage__order", "sequence")
    )


def push_results(tournament, session=None, *, dry_run=True):
    """Push ``tournament``'s eligible results to CatiGoal.

    ``session`` must be an authenticated CatigoalSession when ``dry_run`` is
    False; it is ignored when dry_run is True. Returns a :class:`PushReport`.
    """
    if not dry_run and (session is None or not session.is_authenticated):
        raise CatigoalError("A live push requires an authenticated CatiGoal session.")

    report = PushReport(dry_run=dry_run)
    all_matches = Match.objects.filter(stage__league__tournament=tournament).count()
    eligible = list(_eligible_matches(tournament))
    report.skipped = all_matches - len(eligible)

    for m in eligible:
        number = (m.external_ref or {}).get("catigoal", {}).get("number")
        if number is None:
            # Not a CatiGoal-originated match (hand-built here) — cannot map it
            # to a CatiGoal row, so count it as skipped, not failed.
            report.skipped += 1
            continue
        payload = build_match_update_payload(
            match_number=number,
            home_goals=m.home_goals,
            away_goals=m.away_goals,
            home_points=m.home_points,
            away_points=m.away_points,
        )
        item = PushItem(match_id=m.pk, code=m.code, number=number, payload=payload)
        if dry_run:
            item.ok = True
            report.pushed.append(item)
            continue
        try:
            status, body = session.update_match_result(payload)
            if status == 200:
                item.ok = True
                report.pushed.append(item)
            else:
                item.error = f"HTTP {status}: {body[:200]}"
                report.failed.append(item)
        except CatigoalError as exc:
            item.error = str(exc)
            report.failed.append(item)
    return report

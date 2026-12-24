"""The final ranking is published by hand (D-V4-14).

Live standings and match results stay public (decision V3). What stays internal until a host
presses "Publish" is the *declaration*: the table labelled "Final ranking", and a knockout
stage's ranking as a whole (S08b). Hosts and staff who may edit the schedule always see them,
marked internal, so they can review and fix results first. The award ranking is staff only and
has no public page.

* Final ranking: ``League.final_ranking_published_at`` (empty = internal).
"""

from __future__ import annotations

from django.utils import timezone

from core.archive import lock_tournament
from core.roles import Cap
from core.stage_summary import fixture_summaries


def final_ranking_published(league) -> bool:
    return league.final_ranking_published_at is not None


def final_ranking_ready(league) -> bool:
    """The league's last stage is played out (every match closed, every Swiss round paired and
    reported), so its ranking is the final one."""
    last = league.stages.order_by("-order").first()
    if last is None:
        return False
    summary = fixture_summaries([last], with_changes=False).get(last.pk)
    return summary is not None and summary.is_complete


def final_ranking_context(league, caps) -> dict:
    """Template flags for a viewer with ``caps``: ``final_published``; ``can_publish_overall``
    (may press the button); ``final_visible`` (the "Final ranking" wording shows: published, or
    the viewer is a host who reviews it first). Everyone else sees live standings only."""
    published = final_ranking_published(league)
    can_publish = Cap.SCHEDULE_EDIT in caps
    return {
        "final_published": published,
        "can_publish_overall": can_publish,
        "final_visible": published or can_publish,
    }


def set_final_ranking_published(league, published: bool) -> bool:
    """Publish, republish or unpublish the league's final ranking; True when something changed.

    Publishing takes a snapshot of the place overrides, which is what the public sees; publishing
    again while published takes a new one (the "publish the changes" button)."""
    from soccer.results import place_overrides

    if not published:
        if not final_ranking_published(league):
            return False
        league.final_ranking_published_at = None
        league.final_ranking_published_places = None
        league.save(update_fields=["final_ranking_published_at", "final_ranking_published_places"])
        return True
    snapshot = place_overrides.snapshot_for(league)
    if final_ranking_published(league) and not place_overrides.unpublished_change(
        league, snapshot["stage"] if snapshot else None
    ):
        return False
    league.final_ranking_published_at = timezone.now()
    league.final_ranking_published_places = snapshot
    league.save(update_fields=["final_ranking_published_at", "final_ranking_published_places"])
    return True


def lock(tournament):
    return lock_tournament(tournament.pk)

"""The Simulation judge page URL, shared between tests (``_simulation_stage`` and
``_simulation_run`` live in ``views_helpers``)."""

from django.urls import reverse


def _judge_url(tournament, league, stage, run):
    return reverse(
        "rescue:stage_run_judge_simulation",
        kwargs={
            "slug": tournament.slug,
            "abbrev": league.abbrev,
            "pk": stage.pk,
            "run_pk": run.pk,
        },
    )

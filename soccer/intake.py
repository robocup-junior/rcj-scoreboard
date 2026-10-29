"""What a receiving stage takes from its source's standings: "places X-Y" (#378).

The numbers live on the receiving stage's ``SoccerStageConfig`` (``takes_from_place`` /
``takes_to_place``), so several stages can draw from one source: Finals takes 1-4,
Consolation 5-8. The source's own standings cut line is derived from them.
"""


def places(config) -> tuple[int, int | None]:
    """``(first, last)`` place taken; ``last`` is ``None`` for "every team from ``first``"."""
    if config is None:
        return 1, None
    return (getattr(config, "takes_from_place", None) or 1), getattr(config, "takes_to_place", None)


def places_label(config) -> str:
    first, last = places(config)
    if last is None:
        return "every team" if first == 1 else f"every team from place {first}"
    return f"place {first}" if first == last else f"places {first}-{last}"


def take(config, rows, capacity):
    """The slice of ranked ``rows`` a stage takes: ``capacity`` rows from the first place."""
    first = places(config)[0]
    return rows[first - 1 : first - 1 + capacity]


def cut_place(config, capacity) -> int:
    """The last place taken: where the cut line falls in the source standings."""
    return places(config)[0] - 1 + capacity


def cut_for(source) -> int | None:
    """The cut line drawn on ``source``'s standings: the last place taken by the stage that
    starts at the top (else the first receiver), or ``None`` when no stage takes a fixed
    number of teams."""
    from soccer.models import SoccerStageConfig

    receiver = (
        SoccerStageConfig.objects.filter(seed_source_stage=source, takes_to_place__isnull=False)
        .order_by("takes_from_place", "stage__order")
        .first()
    )
    return receiver.takes_to_place if receiver else None

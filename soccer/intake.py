"""What a receiving stage takes from its source's standings: "places X-Y" (#378).

The places are **derived** (BRK-1 a), never typed: a knockout takes the top ``se_bracket_size``
of its source; a stage ticked "takes the teams the stage before left out"
(``takes_left_out``) takes the next places after what an earlier stage of the same source
takes (Finals 1-4, Consolation 5-8); any other receiver takes everyone. ``derive_places`` works
the pair out and its writers store it in ``SoccerStageConfig.takes_from_place`` /
``takes_to_place``, which every reader (auto-seed, the cut line) still reads. The source's own
standings cut line follows from them.
"""


def derive_places(*, size, left_out, earlier_to) -> tuple[int, int | None]:
    """``(first, last)`` for a receiver: ``size`` is the knockout size (``None``: not a
    knockout, takes everyone from ``first``); ``earlier_to`` is the last place an earlier stage
    of the same source takes (``None``: none does, or it takes everyone)."""
    first = earlier_to + 1 if left_out and earlier_to else 1
    return first, (first - 1 + size if size else None)


def earlier_cut(stage, source) -> int | None:
    """The last place the nearest earlier stage of ``stage``'s league takes from ``source``."""
    from soccer.models import SoccerStageConfig

    earlier = SoccerStageConfig.objects.filter(
        seed_source_stage=source, stage__league_id=stage.league_id, takes_to_place__isnull=False
    )
    if stage.pk is not None:  # a stage not saved yet is appended after every other
        earlier = earlier.filter(stage__order__lt=stage.order)
    config = earlier.order_by("-stage__order").first()
    return config.takes_to_place if config else None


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

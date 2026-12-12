"""Helpers shared between tests, moved out of ``test_tournament_views``."""


def _update_payload(tournament, **overrides):
    fields = [
        "name",
        "slug",
        "timezone",
        "is_public",
        "show_join_link_to_members",
        "accept_volunteer_requests",
        "description",
    ]
    return {
        **{name: getattr(tournament, name) for name in fields},
        "start_date": tournament.start_date.isoformat(),
        "end_date": tournament.end_date.isoformat(),
        **overrides,
    }

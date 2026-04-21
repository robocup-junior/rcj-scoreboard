"""Tests for the placeholder resolution service (#24)."""


class TestResolverPublicSurface:
    def test_importable_from_soccer_fixtures(self):
        from soccer.fixtures import resolve_downstream_placeholders  # noqa: F401

    def test_is_callable(self):
        from soccer.fixtures import resolve_downstream_placeholders

        assert callable(resolve_downstream_placeholders)

from django.core.exceptions import ValidationError


class FixtureGenerationError(ValidationError):
    """Fixture generation refused; a ValidationError so callers catch one family."""

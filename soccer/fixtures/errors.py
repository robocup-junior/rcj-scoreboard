"""Shared fixture-generation error types.

Subclassing ``django.core.exceptions.ValidationError`` keeps failures
on the same surface as ``Match._validate()`` / admin-form errors — the
caller sees the same exception family whether generation refused at
the guard stage or the ORM rejected a row mid-write.
"""

from django.core.exceptions import ValidationError


class FixtureGenerationError(ValidationError):
    """Raised when fixture generation cannot proceed."""

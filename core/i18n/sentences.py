"""Parts of sentences in the reader's language."""

from functools import reduce

from django.utils.translation import gettext as _


def joined(words) -> str:
    """``A and B and C``; empty without words."""
    words = list(words)
    if not words:
        return ""
    return reduce(
        lambda before, last: _("%(words)s and %(last)s") % {"words": before, "last": last}, words
    )

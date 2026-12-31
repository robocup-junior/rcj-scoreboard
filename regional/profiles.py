"""An account's one profile: the name on the account, and what the profile adds to it."""

from pathlib import PurePath

from django.core.exceptions import ValidationError

from regional.models import Profile

#: What the forms ask a person about themselves, besides the picture.
ACCOUNT_FIELDS = ("first_name", "last_name")
PROFILE_FIELDS = ("affiliation", "bio", "contact")

#: What a picture may be: the file ending, with the format and the content type it stands for.
PICTURE_TYPES = {
    ".jpg": ("JPEG", "image/jpeg"),
    ".jpeg": ("JPEG", "image/jpeg"),
    ".png": ("PNG", "image/png"),
    ".webp": ("WEBP", "image/webp"),
}
PICTURE_MAX_BYTES = 5 * 1024 * 1024


def of(user) -> Profile | None:
    return getattr(user, "regional_profile", None)


def validate_picture(upload) -> None:
    """Refuse an upload that is not a JPEG, PNG or WebP picture of at most 5 MB. ``upload``
    was read by an ``ImageField``, which names the format it found in the file."""
    expected = PICTURE_TYPES.get(PurePath(upload.name).suffix.lower())
    if expected is None or upload.image.format != expected[0]:
        raise ValidationError("Upload a JPEG, PNG or WebP picture.")
    if upload.size > PICTURE_MAX_BYTES:
        raise ValidationError("The picture is larger than 5 MB.")


def picture_content_type(picture) -> str:
    found = PICTURE_TYPES.get(PurePath(picture.name).suffix.lower())
    return found[1] if found else "application/octet-stream"


def save_person(user, values: dict) -> Profile:
    """Write the account's name and its profile from the ``ACCOUNT_FIELDS`` and
    ``PROFILE_FIELDS`` in ``values``."""
    for name in ACCOUNT_FIELDS:
        setattr(user, name, values[name])
    user.save(update_fields=ACCOUNT_FIELDS)
    profile, _ = Profile.objects.update_or_create(
        user=user, defaults={name: values[name] for name in PROFILE_FIELDS}
    )
    user.regional_profile = profile
    return profile


def fill_blanks(user, *, name: str, affiliation: str) -> None:
    """Give an account without a name or an affiliation the ones somebody else entered for it.
    What the person wrote themselves is never replaced."""
    if name and not user.get_full_name():
        user.first_name, _, user.last_name = name.strip().rpartition(" ")
        if not user.first_name:
            user.first_name, user.last_name = user.last_name, ""
        user.save(update_fields=ACCOUNT_FIELDS)
    profile = of(user)
    if affiliation and profile is None:
        user.regional_profile = Profile.objects.create(user=user, affiliation=affiliation)

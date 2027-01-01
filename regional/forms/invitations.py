"""The form on the page that accepts an invitation."""

from django import forms

from regional.forms.founding import add_profile_fields, profile_values


class AcceptForm(forms.Form):
    """Accepting an invitation. A person with no part in the region yet says who they are:
    their name and profile, the same in every region."""

    def __init__(self, *args, person=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.asks_profile = person is not None
        if person is not None:
            add_profile_fields(self, person)

    def profile(self) -> dict | None:
        return profile_values(self.cleaned_data) if self.asks_profile else None

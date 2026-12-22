"""The Settings tab's response times: for each kind of volunteer to-do
(``core.people.response_times.KINDS``), the days after what started the wait and the date it is
due by. Either may be empty; both empty: that kind has no due time. Zero days is allowed: the
to-do is due as soon as it starts."""

from django import forms

from core.concurrency import ModelForm
from core.models import Tournament
from core.people.response_times import KINDS


class ResponseTimesForm(ModelForm):
    class Meta:
        model = Tournament
        fields = tuple(name for kind in KINDS for name in (kind.days_field, kind.by_field))
        widgets = {kind.by_field: forms.DateInput(attrs={"type": "date"}) for kind in KINDS}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        for kind in KINDS:
            days, by = self.fields[kind.days_field], self.fields[kind.by_field]
            days.label = f"{kind.label}: days after {kind.after}"
            by.label = f"{kind.label}: due by"
            days.widget.attrs.update({"class": "form-control", "min": 0})
            by.widget.attrs["class"] = "form-control"

    def rows(self):
        """(kind, days field, date field) per kind, in the order of ``KINDS``: the card's table."""
        return [(kind, self[kind.days_field], self[kind.by_field]) for kind in KINDS]

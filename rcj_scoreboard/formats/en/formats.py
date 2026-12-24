"""Scoreboard display formats: month names, a 24-hour clock, and the zone after every time
(``T`` is the active zone's abbreviation, e.g. ``CET``). A naive ``datetime.time``, such as a
daily opening hour, has no zone: write it with ``|time:"H:i"``, or a blank stands where the zone
would be. Django's input formats stay for form parsing."""

DATE_FORMAT = SHORT_DATE_FORMAT = "j M Y"
TIME_FORMAT = "H:i T"
DATETIME_FORMAT = SHORT_DATETIME_FORMAT = "j M Y H:i T"

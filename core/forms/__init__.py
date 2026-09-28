import zoneinfo

TIMEZONE_CHOICES = sorted((tz, tz) for tz in zoneinfo.available_timezones())

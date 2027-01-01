from django.apps import AppConfig


class RegionalConfig(AppConfig):
    """Regional committees: founding a region, electing its board, keeping its bylaws.

    A prototype (Prehistoriq Shape 67). The Federation's side of accreditation lives in
    rcj-slot-manager; this app covers what a region does itself.
    """

    name = "regional"

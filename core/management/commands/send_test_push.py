"""Send one test notification to the app on each device of a person (#746).

    python manage.py send_test_push referee@example.org

Prints for each device whether the push service took the message (``core.notifications.push.trial``).
"""

from django.core.management.base import BaseCommand, CommandError

from core.app_api.models import AppDevice
from core.notifications.push.fcm import NotConfigured
from core.notifications.push.trial import send_test


class Command(BaseCommand):
    help = "Send one test push notification to the devices of an e-mail address."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, **options):
        devices = list(AppDevice.objects.taking_push().filter(user__email__iexact=options["email"]))
        if not devices:
            raise CommandError("No device of this address has notifications switched on.")
        try:
            results = send_test(devices)
        except NotConfigured as exc:
            raise CommandError(str(exc)) from None
        for line, _taken in results:
            self.stdout.write(line)
        refused = sum(not taken for _line, taken in results)
        if refused:
            raise CommandError(f"{refused} of {len(devices)} not accepted.")

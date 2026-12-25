"""Send one test notification to the app on each device of a person (#746).

    python manage.py send_test_push referee@example.org

Prints for each device whether the push service took the message. It sends in test mode too, and
while sending is switched off, and it changes nothing here: a device the service refuses is
only named.
"""

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core.app_api.models import AppDevice
from core.notifications.push import fcm, message


class Command(BaseCommand):
    help = "Send one test push notification to the devices of an e-mail address."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, **options):
        devices = list(AppDevice.objects.taking_push().filter(user__email__iexact=options["email"]))
        if not devices:
            raise CommandError("No device of this address has notifications switched on.")
        try:
            sender = fcm.configured_sender()
        except fcm.NotConfigured as exc:
            raise CommandError(str(exc)) from None
        refused = 0
        for device in devices:
            outcome = sender.send(
                device.push_token,
                message.build(
                    title="Test notification",
                    body="Notifications from the scoreboard reach this device.",
                    kind="test",
                    path="/app/",
                    now=timezone.now(),
                ),
            )
            taken = outcome.kind == fcm.SENT
            refused += not taken
            state = "accepted" if taken else f"not accepted ({outcome.code})"
            self.stdout.write(f"{device}, app {device.app_version or 'unknown'}: {state}")
        if refused:
            raise CommandError(f"{refused} of {len(devices)} not accepted.")

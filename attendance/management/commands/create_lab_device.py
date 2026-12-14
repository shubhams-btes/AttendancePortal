import secrets
from django.core.management.base import BaseCommand
from attendance.models import Device


class Command(BaseCommand):
    help = "Create a lab device and print its setup URL."

    def add_arguments(self, parser):
        parser.add_argument("name", type=str, help='Device name, e.g. "AI Lab iPad"')
        parser.add_argument("--base-url", default="https://attendance.btes.co.in",
                            help="Base URL of the live site")

    def handle(self, *args, **opts):
        device = Device.objects.create(name=opts["name"], token=secrets.token_urlsafe(32))
        url = f'{opts["base_url"]}/attendance/lab/setup/{device.token}/'
        self.stdout.write(self.style.SUCCESS(f"Device created: {device.name}"))
        self.stdout.write(self.style.SUCCESS(f"SETUP URL: {url}"))
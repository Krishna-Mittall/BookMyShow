from django.core.management.base import BaseCommand

from movies.scheduling import extend_shows


class Command(BaseCommand):
    help = 'Repeat each screen\'s latest weekly timetable so shows exist for the coming days (demo / training data).'

    def add_arguments(self, parser):
        parser.add_argument('--days', type=int, default=21, help='Create shows up to this many days ahead (default 21)')

    def handle(self, *args, **opts):
        count = extend_shows(opts['days'])
        self.stdout.write(self.style.SUCCESS(f'Created {count} new show(s) up to {opts["days"]} days ahead.'))

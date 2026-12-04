from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from bookmyseat.testing import make_movie, make_screen
from movies.models import Seat, Show
from movies.scheduling import extend_shows


class ExtendShowsTests(TestCase):
    def setUp(self):
        self.screen = make_screen(rows=2, seats_per_row=3)
        self.movie = make_movie()
        now = timezone.now()
        # last week's timetable: one show every day at the same time, ending 2 days ago
        for back in range(2, 9):
            Show.objects.create(movie=self.movie, screen=self.screen, start_time=now - timedelta(days=back), price=210)

    def test_creates_future_shows_with_seats(self):
        created = extend_shows(days_ahead=10)
        self.assertGreaterEqual(created, 9)
        future = Show.objects.filter(start_time__gt=timezone.now())
        self.assertEqual(future.count(), created)
        self.assertEqual(Seat.objects.filter(show__in=future).count(), created * 6)
        self.assertTrue(all(show.price == 210 and show.total_seats == 6 for show in future))

    def test_is_idempotent_and_never_clashes(self):
        extend_shows(days_ahead=10)
        total = Show.objects.count()
        self.assertEqual(extend_shows(days_ahead=10), 0)
        self.assertEqual(Show.objects.count(), total)
        starts = list(Show.objects.filter(screen=self.screen).values_list('start_time', flat=True))
        self.assertEqual(len(starts), len(set(starts)))

    def test_skips_days_before_release(self):
        upcoming = make_movie('Upcoming', release_days_ago=-5)
        Show.objects.all().delete()
        Show.objects.create(movie=upcoming, screen=self.screen, start_time=timezone.now() - timedelta(days=1), price=200)
        extend_shows(days_ahead=10)
        tomorrow = timezone.localdate() + timedelta(days=1)
        early = [s for s in Show.objects.filter(movie=upcoming) if timezone.localtime(s.start_time).date() < upcoming.release_date]
        self.assertEqual([s for s in early if timezone.localtime(s.start_time).date() >= tomorrow], [])

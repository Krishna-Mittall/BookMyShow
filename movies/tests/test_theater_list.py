from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from bookmyseat.testing import make_movie, make_screen, make_show, make_user
from movies.models import Seat, Show


class TheaterListTests(TestCase):
    """The "choose a show" page between the movie details and the seat map."""

    def setUp(self):
        self.movie = make_movie('Showcase')
        self.pvr = make_screen('Gwalior', 'PVR', 'S1', rows=1, seats_per_row=3)
        self.inox = make_screen('Delhi', 'INOX', 'S1', rows=1, seats_per_row=2)
        self.url = f'/movies/{self.movie.pk}/theaters'

    def test_lists_upcoming_shows_grouped_by_theater_with_links_to_the_seat_map(self):
        a = make_show(self.movie, self.pvr, hours_from_now=30, price=220)
        b = make_show(self.movie, self.inox, hours_from_now=31, price=180)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        for text in ('PVR, Gwalior', 'INOX, Delhi', '220', '180'):
            self.assertContains(resp, text)
        self.assertContains(resp, f'/movies/theater/{a.pk}/seats/book/')
        self.assertContains(resp, f'/movies/theater/{b.pk}/seats/book/')

    def test_past_shows_are_not_listed(self):
        Show.objects.create(movie=self.movie, screen=self.pvr, start_time=timezone.now() - timedelta(hours=1))
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'no shows are available')

    def test_sold_out_show_has_no_link_and_shows_remaining_seats(self):
        full = make_show(self.movie, self.inox, hours_from_now=30)
        Seat.objects.filter(show=full).update(status=Seat.BOOKED)
        open_show = make_show(self.movie, self.pvr, hours_from_now=30)
        Show.objects.filter(pk=open_show.pk).update(start_time=full.start_time + timedelta(minutes=1))   # same day
        resp = self.client.get(self.url)
        self.assertContains(resp, 'Sold out')
        self.assertNotContains(resp, f'/movies/theater/{full.pk}/seats/book/')
        self.assertContains(resp, '3 left')
        self.assertContains(resp, f'/movies/theater/{open_show.pk}/seats/book/')

    def test_city_and_date_filters(self):
        make_show(self.movie, self.pvr, hours_from_now=30)
        make_show(self.movie, self.inox, hours_from_now=31)
        city = self.inox.theater.city_id
        resp = self.client.get(f'{self.url}?city={city}')
        self.assertContains(resp, 'INOX, Delhi')
        self.assertNotContains(resp, 'PVR, Gwalior')
        later = make_show(self.movie, self.pvr, hours_from_now=24 * 4)
        day = timezone.localtime(later.start_time).date().isoformat()
        resp = self.client.get(f'{self.url}?date={day}')
        self.assertContains(resp, f'/movies/theater/{later.pk}/seats/book/')

    def test_junk_parameters_do_not_break_the_page(self):
        make_show(self.movie, self.pvr, hours_from_now=30)
        self.assertEqual(self.client.get(f'{self.url}?city=abc&date=nonsense').status_code, 200)

    def test_works_when_logged_in_and_404_for_unknown_movie(self):
        self.client.force_login(make_user('viewer'))
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get('/movies/99999/theaters').status_code, 404)

    def test_every_site_page_renders(self):
        """Smoke test: no page of the site may raise (this is how the dead template block was found)."""
        show = make_show(self.movie, self.pvr, hours_from_now=30)
        user = make_user('walker')
        self.client.force_login(user)
        for url in ('/', '/movies/', f'/movies/{self.movie.pk}/', self.url, f'/movies/theater/{show.pk}/seats/book/',
                    f'/movies/theater/{show.pk}/seats/status/', '/profile/'):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.logout()
        for url in ('/login/', '/register/', '/password-reset/'):
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.assertLess(self.client.get('/reset-password/').status_code, 400)

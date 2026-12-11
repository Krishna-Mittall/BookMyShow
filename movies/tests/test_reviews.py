from datetime import timedelta

from django.contrib.admin.sites import site as admin_site
from django.core.exceptions import ValidationError
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from bookmyseat.testing import PNG, make_booking, make_movie, make_screen, make_show, make_user
from movies.models import Movie, MoviePoster, Review, ReviewReport, Show, extract_youtube_id, validate_youtube_url


class TrailerTests(TestCase):
    def test_youtube_id_extraction(self):
        vid = 'dQw4w9WgXcQ'
        good = [f'https://www.youtube.com/watch?v={vid}', f'https://youtube.com/watch?v={vid}&t=10s',
                f'https://youtu.be/{vid}', f'https://youtu.be/{vid}?si=abc', f'https://www.youtube.com/embed/{vid}',
                f'https://m.youtube.com/watch?v={vid}', f'https://www.youtube.com/shorts/{vid}',
                f'https://www.youtube-nocookie.com/embed/{vid}']
        for url in good:
            self.assertEqual(extract_youtube_id(url), vid, url)

    def test_everything_else_is_rejected(self):
        bad = ['', None, 'https://evil.com/watch?v=dQw4w9WgXcQ', 'https://youtube.com.evil.com/watch?v=dQw4w9WgXcQ',
               'javascript:alert(1)', 'data:text/html,<script>alert(1)</script>', 'ftp://youtube.com/watch?v=dQw4w9WgXcQ',
               'https://www.youtube.com/watch?v=short', 'https://www.youtube.com/watch?v="><script>',
               'https://www.youtube.com/', 'https://vimeo.com/12345']
        for url in bad:
            self.assertIsNone(extract_youtube_id(url), url)
            if url:
                with self.assertRaises(ValidationError):
                    validate_youtube_url(url)

    def test_embed_url_is_built_from_the_video_id_only(self):
        movie = make_movie(trailer_url='https://www.youtube.com/watch?v=dQw4w9WgXcQ&autoplay=1&evil=x')
        self.assertEqual(movie.trailer_embed_url,
                         'https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0&modestbranding=1')

    def test_detail_page_embeds_sandboxed_nocookie_iframe_and_no_iframe_without_trailer(self):
        with_trailer = make_movie('With', trailer_url='https://youtu.be/dQw4w9WgXcQ')
        html = self.client.get(f'/movies/{with_trailer.pk}/').content.decode()
        self.assertIn('src="https://www.youtube-nocookie.com/embed/dQw4w9WgXcQ?rel=0&amp;modestbranding=1"', html)
        self.assertIn('sandbox="allow-scripts allow-same-origin allow-presentation"', html)
        without = make_movie('Without')
        self.assertNotIn('<iframe', self.client.get(f'/movies/{without.pk}/').content.decode())

    def test_model_validation_rejects_non_youtube_links(self):
        movie = make_movie()
        movie.trailer_url = 'https://evil.example/video'
        with self.assertRaises(ValidationError):
            movie.full_clean()


class ReviewFlowTests(TestCase):
    def setUp(self):
        self.movie = make_movie('Reviewable', duration_minutes=120)
        self.screen = make_screen(rows=1, seats_per_row=5)
        self.user = make_user('viewer')
        self.client.force_login(self.user)
        self.url = f'/movies/{self.movie.pk}/review/'

    def watched(self, user=None, hours_ago=5):
        show = Show.objects.create(movie=self.movie, screen=self.screen,
                                   start_time=timezone.now() - timedelta(hours=hours_ago), price=200)
        return make_booking(user or self.user, show)

    def post(self, rating='8', text='Great'):
        return self.client.post(self.url, {'rating': rating, 'text': text}, follow=True)

    def test_cannot_review_without_booking(self):
        resp = self.post()
        self.assertContains(resp, 'only after you have booked and watched')
        self.assertEqual(Review.objects.count(), 0)

    def test_cannot_review_before_watching(self):
        show = make_show(movie=self.movie, screen=self.screen, hours_from_now=24)
        make_booking(self.user, show)
        self.assertContains(self.post(), 'only after you have booked and watched')
        self.assertEqual(Review.objects.count(), 0)

    def test_cannot_review_while_show_is_still_running(self):
        self.watched(hours_ago=1)                     # 2 hour movie started 1 hour ago
        self.post()
        self.assertEqual(Review.objects.count(), 0)

    def test_cancelled_or_unpaid_booking_does_not_qualify(self):
        show = Show.objects.create(movie=self.movie, screen=self.screen,
                                   start_time=timezone.now() - timedelta(hours=6))
        make_booking(self.user, show, status='cancelled')
        make_booking(self.user, show, status='pending')
        self.post()
        self.assertEqual(Review.objects.count(), 0)

    def test_after_watching_review_is_created_and_marked_verified(self):
        booking = self.watched()
        resp = self.post('9', 'Loved it')
        review = Review.objects.get()
        self.assertEqual((review.rating, review.text, review.is_verified, review.booking), (9, 'Loved it', True, booking))
        self.assertContains(resp, 'Verified viewer')
        self.assertContains(resp, 'Loved it')

    def test_average_rating_is_recalculated_automatically(self):
        self.watched()
        self.post('8')
        other = make_user('other')
        self.watched(user=other)
        self.client.force_login(other)
        self.post('5')
        self.movie.refresh_from_db()
        self.assertEqual((float(self.movie.rating), self.movie.rating_count), (6.5, 2))

    def test_editing_updates_same_review_and_average(self):
        self.watched()
        self.post('4', 'meh')
        self.post('10', 'grew on me')
        self.assertEqual(Review.objects.count(), 1)
        review = Review.objects.get()
        self.assertEqual((review.rating, review.text, review.is_edited), (10, 'grew on me', True))
        self.movie.refresh_from_db()
        self.assertEqual(float(self.movie.rating), 10.0)
        self.assertContains(self.client.get(f'/movies/{self.movie.pk}/'), '(edited)')

    def test_rating_must_be_between_1_and_10(self):
        self.watched()
        for bad in ('0', '11', 'abc', ''):
            self.post(bad)
        self.assertEqual(Review.objects.count(), 0)

    def test_hidden_reviews_are_excluded_from_page_and_average(self):
        self.watched()
        self.post('2', 'terrible')
        Review.objects.update(is_hidden=True)
        Review.objects.get().save()                   # moderator action triggers the signal
        self.movie.refresh_from_db()
        self.assertEqual((float(self.movie.rating), self.movie.rating_count), (0.0, 0))
        self.client.force_login(make_user('someone_else'))
        self.assertNotContains(self.client.get(f'/movies/{self.movie.pk}/'), 'terrible')

    def test_deleting_a_review_updates_average(self):
        self.watched()
        self.post('6')
        Review.objects.get().delete()
        self.movie.refresh_from_db()
        self.assertEqual(self.movie.rating_count, 0)

    def test_anonymous_cannot_review(self):
        self.client.logout()
        resp = self.client.post(self.url, {'rating': 5})
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login/', resp['Location'])

    def test_review_form_visibility(self):
        detail = f'/movies/{self.movie.pk}/'
        self.assertContains(self.client.get(detail), 'Only customers who have booked')
        self.watched()
        self.assertContains(self.client.get(detail), 'Submit review')


class ReportTests(TestCase):
    def setUp(self):
        self.movie = make_movie()
        self.author = make_user('author')
        self.review = Review.objects.create(movie=self.movie, user=self.author, rating=7, text='spammy', is_verified=True)
        self.reader = make_user('reader')
        self.client.force_login(self.reader)
        self.url = f'/movies/review/{self.review.pk}/report/'

    def test_report_is_stored_once_per_user(self):
        self.client.post(self.url, {'reason': 'spam', 'details': 'ads'})
        resp = self.client.post(self.url, {'reason': 'abusive'}, follow=True)
        self.assertContains(resp, 'already reported')
        report = ReviewReport.objects.get()
        self.assertEqual((report.reporter, report.reason, report.is_resolved), (self.reader, 'spam', False))

    def test_cannot_report_own_review_and_reported_review_shows_marker(self):
        self.client.force_login(self.author)
        self.assertContains(self.client.post(self.url, {'reason': 'spam'}, follow=True), 'cannot report your own')
        self.client.force_login(self.reader)
        self.client.post(self.url, {'reason': 'spam'})
        self.assertContains(self.client.get(f'/movies/{self.movie.pk}/'), 'Reported')

    def test_invalid_reason_rejected(self):
        self.client.post(self.url, {'reason': 'nonsense'})
        self.assertEqual(ReviewReport.objects.count(), 0)

    def test_anonymous_cannot_report(self):
        self.client.logout()
        self.assertEqual(self.client.post(self.url, {'reason': 'spam'}).status_code, 302)


class DetailPageTests(TestCase):
    def test_detail_shows_posters_similar_trending_and_recent(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        movie = make_movie('Main', 'Hindi', ['Action'], description='Plot here', certification='A', duration_minutes=135)
        MoviePoster.objects.create(movie=movie, image=SimpleUploadedFile('a.png', PNG, 'image/png'), position=1)
        MoviePoster.objects.create(movie=movie, image=SimpleUploadedFile('b.png', PNG, 'image/png'), position=2)
        make_movie('Twin', 'Hindi', ['Action'])
        html = self.client.get(f'/movies/{movie.pk}/').content.decode()
        for text in ('Plot here', '2h 15m', 'A - Adults only', 'Similar movies', 'Twin', 'Trending now',
                     'Recently released', 'posterMain', 'averageRating'):
            self.assertIn(text, html)
        self.assertEqual(html.count('class="poster-thumb'), 3)         # main image + 2 extra posters

    def test_unknown_movie_404(self):
        self.assertEqual(self.client.get('/movies/9999/').status_code, 404)


class AdminTests(TestCase):
    """Administrators manage everything through the Django admin."""

    @classmethod
    def setUpTestData(cls):
        cls.admin = make_user('boss', is_staff=True, is_superuser=True)

    def setUp(self):
        self.client.force_login(self.admin)

    def test_all_models_are_registered_and_changelists_load(self):
        for model in ('movie', 'genre', 'language', 'castmember', 'city', 'theater', 'screen', 'show', 'seat',
                      'booking', 'review', 'reviewreport'):
            resp = self.client.get(reverse(f'admin:movies_{model}_changelist'))
            self.assertEqual(resp.status_code, 200, model)
        for model in ('payment', 'refund', 'webhookevent'):
            self.assertEqual(self.client.get(reverse(f'admin:payments_{model}_changelist')).status_code, 200)

    def test_movie_add_form_has_all_management_fields_and_poster_inline(self):
        html = self.client.get(reverse('admin:movies_movie_add')).content.decode()
        for field in ('genres', 'language', 'cast_members', 'certification', 'duration_minutes', 'trailer_url',
                      'release_date', 'posters-TOTAL_FORMS', 'description'):
            self.assertIn(field, html)

    def test_admin_rejects_non_youtube_trailer(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        resp = self.client.post(reverse('admin:movies_movie_add'), {
            'name': 'X', 'image': SimpleUploadedFile('p.png', PNG, 'image/png'), 'duration_minutes': 100,
            'certification': 'U', 'release_date': '2026-01-01', 'trailer_url': 'https://evil.example/x',
            'posters-TOTAL_FORMS': 0, 'posters-INITIAL_FORMS': 0})
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'valid YouTube video link')
        self.assertEqual(Movie.objects.count(), 0)

    def test_creating_a_show_in_admin_generates_the_seat_map(self):
        movie, screen = make_movie(), make_screen(rows=2, seats_per_row=6)
        start = timezone.localtime(timezone.now() + timedelta(days=1))
        resp = self.client.post(reverse('admin:movies_show_add'), {
            'movie': movie.pk, 'screen': screen.pk, 'price': '300',
            'start_time_0': start.strftime('%Y-%m-%d'), 'start_time_1': start.strftime('%H:%M:%S')})
        self.assertEqual(resp.status_code, 302, getattr(resp, 'context', None) and resp.context['adminform'].errors)
        show = Show.objects.get()
        self.assertEqual((show.total_seats, show.seats.count()), (12, 12))

    def test_overlapping_shows_on_one_screen_are_rejected(self):
        movie, screen = make_movie(duration_minutes=120), make_screen()
        first = Show.objects.create(movie=movie, screen=screen, start_time=timezone.now() + timedelta(days=1))
        clash = Show(movie=movie, screen=screen, start_time=first.start_time + timedelta(minutes=60))
        with self.assertRaises(ValidationError):
            clash.clean()
        Show(movie=movie, screen=screen, start_time=first.start_time + timedelta(minutes=121)).clean()

    def test_hide_review_action_updates_average(self):
        movie = make_movie()
        r1 = Review.objects.create(movie=movie, user=make_user('a'), rating=10)
        Review.objects.create(movie=movie, user=make_user('b'), rating=2)
        self.client.post(reverse('admin:movies_review_changelist'),
                         {'action': 'hide_reviews', '_selected_action': [r1.pk]})
        movie.refresh_from_db()
        self.assertEqual((float(movie.rating), movie.rating_count), (2.0, 1))

    def test_non_staff_cannot_open_admin(self):
        self.client.force_login(make_user('plain'))
        self.assertEqual(self.client.get(reverse('admin:movies_movie_changelist')).status_code, 302)

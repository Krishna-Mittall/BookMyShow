from datetime import datetime, timedelta, timezone as dt_timezone
from zoneinfo import ZoneInfo

from django.contrib.auth.models import AnonymousUser
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.db import connection
from django.utils import timezone

from bookmyseat.testing import make_booking, make_movie, make_screen, make_show, make_user
from movies.discovery import MovieFilters, recommended_movies, search_movies, similar_movies, trending_movies
from movies.models import Genre, Language, RecentlyViewed, Show

IST = ZoneInfo('Asia/Kolkata')


def at_ist(hour, days_ahead=2):
    """A timezone aware datetime at ``hour`` o'clock Indian time, ``days_ahead`` days from now."""
    day = timezone.localtime(timezone.now()).date() + timedelta(days=days_ahead)
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=IST)


def add_show(movie, screen, hour=18, days_ahead=2, price=200):
    return Show.objects.create(movie=movie, screen=screen, start_time=at_ist(hour, days_ahead), price=price)


def names(filters_query):
    from django.http import QueryDict
    return [m.name for m in search_movies(MovieFilters(QueryDict(filters_query)))]


class FilterTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.gwl_pvr = make_screen('Gwalior', 'PVR', 'S1', rows=1, seats_per_row=2)
        cls.gwl_inox = make_screen('Gwalior', 'INOX', 'S1', rows=1, seats_per_row=2)
        cls.del_pvr = make_screen('Delhi', 'PVR Delhi', 'S1', rows=1, seats_per_row=2)
        cls.action_en = make_movie('Iron Fist', 'English', ['Action', 'Thriller'], rating_count=0, release_days_ago=3)
        cls.drama_hi = make_movie('Ghar Wapsi', 'Hindi', ['Drama'], release_days_ago=40)
        cls.comedy_hi = make_movie('Hasi Mazaak', 'Hindi', ['Comedy'], release_days_ago=200)
        cls.action_hi = make_movie('Dhoom Again', 'Hindi', ['Action'], release_days_ago=20)
        from movies.models import Movie
        Movie.objects.filter(pk=cls.action_en.pk).update(rating=8.5)
        Movie.objects.filter(pk=cls.drama_hi.pk).update(rating=7.0)
        Movie.objects.filter(pk=cls.comedy_hi.pk).update(rating=5.5)
        Movie.objects.filter(pk=cls.action_hi.pk).update(rating=6.5)
        add_show(cls.action_en, cls.gwl_pvr, hour=9, price=150)        # morning, Gwalior PVR
        add_show(cls.action_en, cls.del_pvr, hour=21, price=400)       # night, Delhi
        add_show(cls.drama_hi, cls.gwl_inox, hour=18, price=250)       # evening, Gwalior INOX
        add_show(cls.comedy_hi, cls.del_pvr, hour=14, price=180)       # afternoon, Delhi
        # action_hi has no upcoming shows

    def test_title_search_is_case_insensitive_substring(self):
        self.assertEqual(names('search=iron'), ['Iron Fist'])
        self.assertEqual(sorted(names('search=a')), ['Dhoom Again', 'Ghar Wapsi', 'Hasi Mazaak'])

    def test_genre_filter_single_and_multiple_without_duplicates(self):
        self.assertEqual(sorted(names(f'genre={Genre.objects.get(name="Action").id}')), ['Dhoom Again', 'Iron Fist'])
        both = f'genre={Genre.objects.get(name="Action").id}&genre={Genre.objects.get(name="Thriller").id}'
        self.assertEqual(sorted(names(both)), ['Dhoom Again', 'Iron Fist'])      # Iron Fist matches twice, listed once

    def test_language_filter(self):
        hindi = Language.objects.get(name='Hindi').id
        self.assertEqual(sorted(names(f'language={hindi}')), ['Dhoom Again', 'Ghar Wapsi', 'Hasi Mazaak'])

    def test_city_and_theater_filters(self):
        gwl = self.gwl_pvr.theater.city_id
        self.assertEqual(sorted(names(f'city={gwl}')), ['Ghar Wapsi', 'Iron Fist'])
        self.assertEqual(sorted(names(f'theater={self.del_pvr.theater_id}')), ['Hasi Mazaak', 'Iron Fist'])

    def test_release_date_range(self):
        today = timezone.localdate()
        frm = (today - timedelta(days=45)).isoformat()
        to = (today - timedelta(days=10)).isoformat()
        self.assertEqual(sorted(names(f'release_from={frm}&release_to={to}')), ['Dhoom Again', 'Ghar Wapsi'])
        self.assertEqual(names(f'release_from={(today - timedelta(days=5)).isoformat()}'), ['Iron Fist'])

    def test_minimum_rating(self):
        self.assertEqual(sorted(names('rating=7')), ['Ghar Wapsi', 'Iron Fist'])
        self.assertEqual(names('rating=9'), [])

    def test_show_time_of_day_uses_local_time(self):
        self.assertEqual(names('time=morning'), ['Iron Fist'])
        self.assertEqual(names('time=afternoon'), ['Hasi Mazaak'])
        self.assertEqual(names('time=evening'), ['Ghar Wapsi'])
        self.assertEqual(names('time=night'), ['Iron Fist'])

    def test_show_date(self):
        add_show(self.action_hi, self.gwl_pvr, hour=11, days_ahead=5)
        day = at_ist(11, 5).date().isoformat()
        self.assertEqual(names(f'show_date={day}'), ['Dhoom Again'])

    def test_show_level_filters_must_match_the_same_show(self):
        # Iron Fist runs mornings in Gwalior and nights in Delhi - never a night show in Gwalior
        gwl = self.gwl_pvr.theater.city_id
        self.assertEqual(names(f'city={gwl}&time=morning'), ['Iron Fist'])
        self.assertEqual(names(f'city={gwl}&time=night'), [])

    def test_filters_combine(self):
        hindi = Language.objects.get(name='Hindi').id
        self.assertEqual(names(f'language={hindi}&rating=7&city={self.gwl_inox.theater.city_id}'), ['Ghar Wapsi'])

    def test_past_shows_do_not_count(self):
        Show.objects.create(movie=self.action_hi, screen=self.gwl_pvr, start_time=timezone.now() - timedelta(days=1))
        self.assertNotIn('Dhoom Again', names(f'city={self.gwl_pvr.theater.city_id}'))

    def test_garbage_parameters_are_ignored(self):
        self.assertEqual(len(names('rating=abc&genre=x&city=&release_from=notadate&time=bogus&sort=hack')), 4)


class SortTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        screen = make_screen(rows=1, seats_per_row=5)
        user = make_user('buyer')
        from movies.models import Movie
        cls.a = make_movie('A cheap old', release_days_ago=100)
        cls.b = make_movie('B pricey new', release_days_ago=1)
        cls.c = make_movie('C popular', release_days_ago=50)
        cls.d = make_movie('D no shows', release_days_ago=10)
        for movie, rating in ((cls.a, 6.0), (cls.b, 9.0), (cls.c, 7.5), (cls.d, 8.0)):
            Movie.objects.filter(pk=movie.pk).update(rating=rating)
        add_show(cls.a, screen, hour=9, days_ahead=1, price=100)
        add_show(cls.b, screen, hour=13, days_ahead=1, price=500)
        c_show = add_show(cls.c, screen, hour=17, days_ahead=1, price=250)
        make_booking(user, c_show, seats=4)
        make_booking(user, add_show(cls.a, screen, hour=21, days_ahead=1, price=100), seats=1)

    def order(self, sort):
        return [m.name for m in search_movies(MovieFilters(__import__('django.http', fromlist=['QueryDict']).QueryDict(f'sort={sort}')))]

    def test_popularity_is_tickets_sold(self):
        self.assertEqual(self.order('popularity')[:2], ['C popular', 'A cheap old'])

    def test_newest(self):
        self.assertEqual(self.order('newest'), ['B pricey new', 'D no shows', 'C popular', 'A cheap old'])

    def test_rating(self):
        self.assertEqual(self.order('rating'), ['B pricey new', 'D no shows', 'C popular', 'A cheap old'])

    def test_price_low_to_high_puts_movies_without_shows_last(self):
        self.assertEqual(self.order('price_low'), ['A cheap old', 'C popular', 'B pricey new', 'D no shows'])

    def test_price_high_to_low(self):
        self.assertEqual(self.order('price_high'), ['B pricey new', 'C popular', 'A cheap old', 'D no shows'])


class ListViewTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.screen = make_screen(rows=1, seats_per_row=2)
        for i in range(25):
            movie = make_movie(f'Movie {i:02d}', genres=['Action', 'Drama'] if i % 2 else ['Comedy'],
                               release_days_ago=i)
            add_show(movie, cls.screen, hour=9 + (i % 12), days_ahead=1 + i % 3, price=100 + i)

    def test_count_and_pagination(self):
        resp = self.client.get('/movies/')
        self.assertContains(resp, '<strong>25</strong> movies found')
        self.assertEqual(len(resp.context['movies']), 9)
        self.assertEqual(resp.context['page_obj'].paginator.num_pages, 3)
        page3 = self.client.get('/movies/?page=3')
        self.assertEqual(len(page3.context['movies']), 7)
        self.assertEqual(self.client.get('/movies/?page=999').context['movies'].number, 3)   # out of range -> last page

    def test_count_updates_with_filters_and_querystring_is_kept_in_pagination_links(self):
        genre = Genre.objects.get(name='Comedy').id
        resp = self.client.get(f'/movies/?genre={genre}&sort=newest')
        self.assertContains(resp, '<strong>13</strong> movies found for your filters')
        self.assertContains(resp, f'genre={genre}&amp;sort=newest&amp;page=2')

    def test_ajax_returns_only_the_results_fragment(self):
        resp = self.client.get('/movies/?search=Movie 0', headers={'X-Requested-With': 'XMLHttpRequest'})
        self.assertNotContains(resp, '<html')
        self.assertContains(resp, 'movies found')
        self.assertContains(resp, 'id="movieList"')

    def test_no_n_plus_one_queries(self):
        with CaptureQueriesContext(connection) as ctx:
            self.client.get('/movies/')
        small = len(ctx)
        for i in range(25, 60):
            make_movie(f'Extra {i}', genres=['Action'])
        with CaptureQueriesContext(connection) as ctx:
            self.client.get('/movies/')
        self.assertEqual(len(ctx), small)                       # more movies, same number of queries
        self.assertLessEqual(len(ctx), 14)

    def test_genre_filter_sql_has_no_distinct_or_join_duplication(self):
        from django.http import QueryDict
        sql = str(search_movies(MovieFilters(QueryDict('genre=1&genre=2&city=1'))).query)
        self.assertNotIn('DISTINCT', sql)
        self.assertIn('EXISTS', sql)

    def test_detail_and_list_pages_render_for_anonymous_and_logged_in(self):
        self.assertEqual(self.client.get('/movies/').status_code, 200)
        self.client.force_login(make_user('viewer'))
        self.assertEqual(self.client.get('/movies/').status_code, 200)
        self.assertEqual(self.client.get('/').status_code, 200)


class RecommendationTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.screen = make_screen(rows=1, seats_per_row=3)
        cls.user = make_user('fan')
        cls.booked = make_movie('Booked Action Hindi', 'Hindi', ['Action'])
        cls.similar = make_movie('Action Hindi 2', 'Hindi', ['Action', 'Thriller'])
        cls.lang_only = make_movie('Hindi Drama', 'Hindi', ['Drama'])
        cls.other = make_movie('English Romance', 'English', ['Romance'])
        cls.unshown = make_movie('Action but no shows', 'Hindi', ['Action'])
        for movie in (cls.booked, cls.similar, cls.lang_only, cls.other):
            add_show(movie, cls.screen, days_ahead=3)
        past = Show.objects.create(movie=cls.booked, screen=cls.screen, start_time=timezone.now() - timedelta(days=2))
        make_booking(cls.user, past)

    def test_booking_history_drives_recommendations_and_booked_movie_is_excluded(self):
        movies, personalised = recommended_movies(self.user)
        titles = [m.name for m in movies]
        self.assertTrue(personalised)
        self.assertEqual(titles[0], 'Action Hindi 2')                 # shares genre + language
        self.assertNotIn('Booked Action Hindi', titles)
        self.assertNotIn('Action but no shows', titles[:2])
        self.assertLess(titles.index('Action Hindi 2'), titles.index('Hindi Drama'))

    def test_recently_viewed_movies_influence_recommendations(self):
        fresh = make_user('browser')
        RecentlyViewed.objects.create(user=fresh, movie=self.other)
        movies, personalised = recommended_movies(fresh)
        self.assertTrue(personalised)
        self.assertIn('English Romance', [m.name for m in movies])

    def test_viewing_a_movie_page_is_recorded(self):
        self.client.force_login(self.user)
        self.client.get(f'/movies/{self.other.pk}/')
        self.assertTrue(RecentlyViewed.objects.filter(user=self.user, movie=self.other).exists())
        before = RecentlyViewed.objects.get(user=self.user, movie=self.other).viewed_at
        self.client.get(f'/movies/{self.other.pk}/')
        self.assertEqual(RecentlyViewed.objects.filter(user=self.user, movie=self.other).count(), 1)
        self.assertGreaterEqual(RecentlyViewed.objects.get(user=self.user, movie=self.other).viewed_at, before)

    def test_no_history_means_no_recommendations(self):
        movies, has_history = recommended_movies(make_user('newbie'))
        self.assertFalse(has_history)
        self.assertEqual(movies, [])
        self.assertEqual(recommended_movies(AnonymousUser())[0], [])

    def test_only_movies_matching_history_are_recommended(self):
        titles = [m.name for m in recommended_movies(self.user)[0]]
        self.assertNotIn('English Romance', titles)            # shares neither genre nor language

    def test_section_shown_on_list_page_with_and_without_filters(self):
        self.client.force_login(self.user)
        self.assertContains(self.client.get('/movies/'), 'Recommended for You')
        self.assertContains(self.client.get('/movies/?search=Action'), 'Recommended for You')

    def test_section_explains_itself_when_there_is_no_history(self):
        self.client.force_login(make_user('newbie2'))
        self.assertContains(self.client.get('/movies/'), 'your recommendations will appear here')


class RelatedMovieTests(TestCase):
    def test_similar_uses_genre_then_language(self):
        base = make_movie('Base', 'Hindi', ['Action', 'Drama'])
        both = make_movie('Both', 'Hindi', ['Action', 'Drama'])
        genre_only = make_movie('GenreOnly', 'English', ['Action'])
        lang_only = make_movie('LangOnly', 'Hindi', ['Comedy'])
        make_movie('Nothing', 'English', ['Comedy'])
        result = [m.name for m in similar_movies(base)]
        self.assertEqual(result, ['Both', 'GenreOnly', 'LangOnly'])

    def test_trending_counts_recent_tickets_and_falls_back_to_top_rated(self):
        screen = make_screen(rows=1, seats_per_row=5)
        hot, cold = make_movie('Hot'), make_movie('Cold')
        user = make_user('u')
        make_booking(user, add_show(hot, screen), seats=3)
        old = make_booking(user, add_show(cold, screen, hour=20), seats=5)
        type(old).objects.filter(pk=old.pk).update(confirmed_at=timezone.now() - timedelta(days=30))
        self.assertEqual([m.name for m in trending_movies(2)], ['Hot', 'Cold'])     # Cold only via fallback

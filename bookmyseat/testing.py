"""Shared helpers for the test-suite."""
from datetime import timedelta

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from bookmyseat.celery import app as celery_app
from movies.models import City, Genre, Language, Movie, Screen, Show, Theater

# 1x1 PNG
PNG = (b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x06\x00\x00\x00\x1f\x15\xc4\x89'
       b'\x00\x00\x00\rIDATx\x9cc\xf8\xff\xff?\x00\x05\xfe\x02\xfe\xa7\x9a\xa0\xa0\x00\x00\x00\x00IEND\xaeB`\x82')


def make_user(username='alice', email=None, password='pass12345', **extra):
    return User.objects.create_user(username=username, email=email or f'{username}@example.com',
                                    password=password, **extra)


def make_movie(name='Test Movie', language='English', genres=('Action',), release_days_ago=10, **extra):
    lang, _ = Language.objects.get_or_create(name=language)
    movie = Movie.objects.create(
        name=name, image=SimpleUploadedFile('p.png', PNG, 'image/png'), language=lang,
        release_date=timezone.localdate() - timedelta(days=release_days_ago), **extra)
    for genre in genres:
        movie.genres.add(Genre.objects.get_or_create(name=genre)[0])
    return movie


def make_screen(city='Gwalior', theater='PVR', name='Screen 1', rows=3, seats_per_row=4, screen_format='2D'):
    city_obj, _ = City.objects.get_or_create(name=city)
    theater_obj, _ = Theater.objects.get_or_create(name=theater, city=city_obj)
    return Screen.objects.get_or_create(
        theater=theater_obj, name=name,
        defaults={'rows': rows, 'seats_per_row': seats_per_row, 'screen_format': screen_format})[0]


def make_show(movie=None, screen=None, hours_from_now=24, price=200, **screen_kwargs):
    movie = movie or make_movie()
    screen = screen or make_screen(**screen_kwargs)
    return Show.objects.create(movie=movie, screen=screen, start_time=timezone.now() + timedelta(hours=hours_from_now),
                               price=price)


class EagerCelery:
    """Mixin: run Celery tasks inline (no broker needed) for the duration of a test class."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls._old_eager = celery_app.conf.task_always_eager
        celery_app.conf.task_always_eager = True

    @classmethod
    def tearDownClass(cls):
        celery_app.conf.task_always_eager = cls._old_eager
        super().tearDownClass()


def make_booking(user, show, seats=1, status='confirmed', confirmed_at=None):
    """A booking row without going through the reservation / payment flow (for report / discovery tests)."""
    from movies.models import Booking
    confirmed_at = confirmed_at or timezone.now()
    return Booking.objects.create(
        user=user, show=show, status=status, seat_count=seats, seats_display=', '.join(f'A{i + 1}' for i in range(seats)),
        total_amount=show.price * seats, confirmed_at=confirmed_at if status == 'confirmed' else None)

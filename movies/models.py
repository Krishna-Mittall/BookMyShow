import re
import secrets
import string
from datetime import timedelta
from urllib.parse import parse_qs, urlparse

from django.conf import settings
from django.contrib.auth.models import User
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.db.models import Avg, Count
from django.utils import timezone


# --------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------

YOUTUBE_HOSTS = {
    'youtube.com', 'www.youtube.com', 'm.youtube.com', 'music.youtube.com',
    'youtu.be', 'www.youtu.be', 'youtube-nocookie.com', 'www.youtube-nocookie.com',
}
YOUTUBE_ID_RE = re.compile(r'^[A-Za-z0-9_-]{11}$')


def extract_youtube_id(url):
    """Return the 11 character video id of a YouTube URL, or None if it is not one.

    Only whitelisted YouTube hosts over http(s) are accepted, so an arbitrary
    URL can never end up inside the ``<iframe src>`` of the movie page.
    """
    if not url:
        return None
    try:
        parsed = urlparse(url.strip())
    except ValueError:
        return None
    if parsed.scheme not in ('http', 'https'):
        return None
    host = (parsed.hostname or '').lower()
    if host not in YOUTUBE_HOSTS:
        return None
    candidate = None
    if host.endswith('youtu.be'):
        candidate = parsed.path.lstrip('/').split('/')[0]
    elif parsed.path == '/watch':
        candidate = parse_qs(parsed.query).get('v', [None])[0]
    else:
        parts = [p for p in parsed.path.split('/') if p]
        if len(parts) >= 2 and parts[0] in ('embed', 'shorts', 'live', 'v'):
            candidate = parts[1]
    if candidate and YOUTUBE_ID_RE.match(candidate):
        return candidate
    return None


def validate_youtube_url(value):
    if not extract_youtube_id(value):
        raise ValidationError('Enter a valid YouTube video link (youtube.com/watch?v=..., youtu.be/... or /embed/...).')


def generate_booking_ref():
    alphabet = string.ascii_uppercase + string.digits
    return 'BMS' + ''.join(secrets.choice(alphabet) for _ in range(9))


def row_label(index):
    """0 -> A, 25 -> Z, 26 -> AA ..."""
    label = ''
    index += 1
    while index:
        index, rem = divmod(index - 1, 26)
        label = chr(65 + rem) + label
    return label


# --------------------------------------------------------------------------
# Catalogue
# --------------------------------------------------------------------------

class Genre(models.Model):
    name = models.CharField(max_length=60, unique=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class Language(models.Model):
    name = models.CharField(max_length=60, unique=True)

    class Meta:
        ordering = ['name']

    def __str__(self):
        return self.name


class CastMember(models.Model):
    ROLE_CHOICES = [
        ('actor', 'Actor'),
        ('director', 'Director'),
        ('producer', 'Producer'),
        ('music', 'Music'),
    ]
    name = models.CharField(max_length=120)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default='actor')

    class Meta:
        ordering = ['name']
        constraints = [models.UniqueConstraint(fields=['name', 'role'], name='uniq_castmember_name_role')]

    def __str__(self):
        return self.name


class Movie(models.Model):
    CERTIFICATION_CHOICES = [
        ('U', 'U - Suitable for all ages'),
        ('UA', 'UA - Parental guidance for children under 12'),
        ('A', 'A - Adults only (18+)'),
        ('S', 'S - Restricted to special audiences'),
    ]

    name = models.CharField(max_length=255)
    image = models.ImageField(upload_to="movies/")
    # Average of the visible user reviews (1-10). Maintained automatically, see update_rating().
    rating = models.DecimalField(max_digits=3, decimal_places=1, default=0, editable=False)
    rating_count = models.PositiveIntegerField(default=0, editable=False)
    description = models.TextField(blank=True, null=True)  # optional

    genres = models.ManyToManyField(Genre, blank=True, related_name='movies')
    language = models.ForeignKey(Language, null=True, blank=True, on_delete=models.SET_NULL, related_name='movies')
    cast_members = models.ManyToManyField(CastMember, blank=True, related_name='movies')
    release_date = models.DateField(default=timezone.localdate, db_index=True)
    duration_minutes = models.PositiveSmallIntegerField(default=120, validators=[MinValueValidator(1)],
                                                        help_text='Running time in minutes')
    certification = models.CharField(max_length=3, choices=CERTIFICATION_CHOICES, default='UA')
    trailer_url = models.URLField(blank=True, validators=[validate_youtube_url],
                                  help_text='YouTube link, e.g. https://www.youtube.com/watch?v=XXXXXXXXXXX')
    created_at = models.DateTimeField(default=timezone.now, editable=False)

    class Meta:
        indexes = [
            models.Index(fields=['-release_date'], name='movie_release_idx'),
            models.Index(fields=['-rating'], name='movie_rating_idx'),
        ]

    def __str__(self):
        return self.name

    # -- trailer ---------------------------------------------------------
    @property
    def trailer_video_id(self):
        return extract_youtube_id(self.trailer_url)

    @property
    def trailer_embed_url(self):
        """Privacy-enhanced embed URL built only from the validated video id."""
        video_id = self.trailer_video_id
        if not video_id:
            return None
        return f'https://www.youtube-nocookie.com/embed/{video_id}?rel=0&modestbranding=1'

    # -- display helpers --------------------------------------------------
    @property
    def duration_display(self):
        hours, minutes = divmod(self.duration_minutes, 60)
        return f'{hours}h {minutes:02d}m' if hours else f'{minutes}m'

    @property
    def cast_names(self):
        return ', '.join(member.name for member in self.cast_members.all())

    @property
    def poster_url(self):
        return self.image.url if self.image else ''

    def update_rating(self):
        """Recalculate the average rating from the visible reviews."""
        stats = self.reviews.filter(is_hidden=False).aggregate(avg=Avg('rating'), total=Count('id'))
        self.rating = round(stats['avg'] or 0, 1)
        self.rating_count = stats['total']
        Movie.objects.filter(pk=self.pk).update(rating=self.rating, rating_count=self.rating_count)


class MoviePoster(models.Model):
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name='posters')
    image = models.ImageField(upload_to='movies/posters/')
    caption = models.CharField(max_length=120, blank=True)
    position = models.PositiveSmallIntegerField(default=0, help_text='Lower numbers are shown first')

    class Meta:
        ordering = ['position', 'id']

    def __str__(self):
        return f'{self.movie.name} poster {self.position}'


# --------------------------------------------------------------------------
# Venues and shows
# --------------------------------------------------------------------------

class City(models.Model):
    name = models.CharField(max_length=100, unique=True)
    state = models.CharField(max_length=100, blank=True)

    class Meta:
        verbose_name_plural = 'cities'
        ordering = ['name']

    def __str__(self):
        return self.name


class Theater(models.Model):
    name = models.CharField(max_length=255)
    city = models.ForeignKey(City, on_delete=models.CASCADE, related_name='theaters')
    address = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ['city__name', 'name']
        constraints = [models.UniqueConstraint(fields=['city', 'name'], name='uniq_theater_city_name')]

    def __str__(self):
        return f'{self.name}, {self.city.name}'


class Screen(models.Model):
    FORMAT_CHOICES = [('2D', '2D'), ('3D', '3D'), ('IMAX 3D', 'IMAX 3D'), ('4DX', '4DX')]

    theater = models.ForeignKey(Theater, on_delete=models.CASCADE, related_name='screens')
    name = models.CharField(max_length=60, default='Screen 1')
    screen_format = models.CharField(max_length=10, choices=FORMAT_CHOICES, default='2D')
    rows = models.PositiveSmallIntegerField(default=8, validators=[MinValueValidator(1), MaxValueValidator(26)])
    seats_per_row = models.PositiveSmallIntegerField(default=12, validators=[MinValueValidator(1), MaxValueValidator(40)])

    class Meta:
        ordering = ['theater__name', 'name']
        constraints = [models.UniqueConstraint(fields=['theater', 'name'], name='uniq_screen_theater_name')]

    def __str__(self):
        return f'{self.theater.name} - {self.name}'

    @property
    def capacity(self):
        return self.rows * self.seats_per_row


class Show(models.Model):
    """A screening of a movie on a screen at a given time (the base project's ``Theater`` row)."""
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name='shows')
    screen = models.ForeignKey(Screen, on_delete=models.CASCADE, related_name='shows')
    start_time = models.DateTimeField()
    price = models.DecimalField(max_digits=8, decimal_places=2, default=250,
                                validators=[MinValueValidator(0)], help_text='Ticket price per seat (INR)')
    total_seats = models.PositiveSmallIntegerField(default=0, editable=False)

    class Meta:
        ordering = ['start_time']
        indexes = [
            models.Index(fields=['movie', 'start_time'], name='show_movie_start_idx'),
            models.Index(fields=['screen', 'start_time'], name='show_screen_start_idx'),
            models.Index(fields=['start_time'], name='show_start_idx'),
        ]

    def __str__(self):
        return f'{self.screen.theater.name} - {self.movie.name} at {self.start_time}'

    @property
    def end_time(self):
        return self.start_time + timedelta(minutes=self.movie.duration_minutes)

    @property
    def theater(self):
        return self.screen.theater

    def clean(self):
        super().clean()
        if self.movie_id and self.screen_id and self.start_time:
            clashes = Show.objects.filter(screen_id=self.screen_id, start_time__lt=self.end_time).exclude(pk=self.pk)
            for other in clashes.select_related('movie'):
                if other.end_time > self.start_time:
                    raise ValidationError(f'This screen is already running "{other.movie.name}" at {other.start_time:%d %b %H:%M}.')

    def save(self, *args, generate_seats=True, **kwargs):
        creating = self._state.adding
        if creating or not self.total_seats:
            self.total_seats = self.screen.capacity
        super().save(*args, **kwargs)
        if creating and generate_seats:
            Seat.objects.bulk_create([
                Seat(show=self, seat_number=f'{row_label(r)}{n}', row=row_label(r), number=n)
                for r in range(self.screen.rows) for n in range(1, self.screen.seats_per_row + 1)
            ])


# --------------------------------------------------------------------------
# Seats and bookings
# --------------------------------------------------------------------------

class Seat(models.Model):
    AVAILABLE, RESERVED, BOOKED = 'available', 'reserved', 'booked'
    STATUS_CHOICES = [(AVAILABLE, 'Available'), (RESERVED, 'Reserved'), (BOOKED, 'Booked')]

    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name='seats')
    seat_number = models.CharField(max_length=10)
    row = models.CharField(max_length=3, blank=True)
    number = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=AVAILABLE)
    reserved_by = models.ForeignKey(User, null=True, blank=True, on_delete=models.SET_NULL, related_name='held_seats')
    reserved_until = models.DateTimeField(null=True, blank=True)
    booking = models.ForeignKey('Booking', null=True, blank=True, on_delete=models.SET_NULL, related_name='seats')

    class Meta:
        constraints = [models.UniqueConstraint(fields=['show', 'seat_number'], name='uniq_seat_show_number')]
        indexes = [
            models.Index(fields=['show', 'status'], name='seat_show_status_idx'),
            models.Index(fields=['status', 'reserved_until'], name='seat_status_until_idx'),
        ]

    def __str__(self):
        return f'{self.seat_number} in {self.show.screen.theater.name}'

    @property
    def is_booked(self):
        return self.status == self.BOOKED


class Booking(models.Model):
    PENDING, CONFIRMED, CANCELLED, FAILED, EXPIRED = 'pending', 'confirmed', 'cancelled', 'failed', 'expired'
    STATUS_CHOICES = [
        (PENDING, 'Pending payment'),
        (CONFIRMED, 'Confirmed'),
        (CANCELLED, 'Cancelled'),
        (FAILED, 'Payment failed'),
        (EXPIRED, 'Expired'),
    ]
    EMAIL_PENDING, EMAIL_SENT, EMAIL_FAILED = 'pending', 'sent', 'failed'
    EMAIL_CHOICES = [(EMAIL_PENDING, 'Pending'), (EMAIL_SENT, 'Sent'), (EMAIL_FAILED, 'Failed')]

    booking_id = models.CharField(max_length=14, unique=True, default=generate_booking_ref, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE)
    show = models.ForeignKey(Show, on_delete=models.CASCADE, related_name='bookings')
    status = models.CharField(max_length=10, choices=STATUS_CHOICES, default=PENDING)
    total_amount = models.DecimalField(max_digits=10, decimal_places=2, default=0)
    seat_count = models.PositiveSmallIntegerField(default=0)
    seats_display = models.CharField(max_length=255, blank=True)

    booked_at = models.DateTimeField(auto_now_add=True)           # when the booking was started
    expires_at = models.DateTimeField(null=True, blank=True)      # end of the 2 minute seat hold
    confirmed_at = models.DateTimeField(null=True, blank=True)    # when payment was verified
    cancelled_at = models.DateTimeField(null=True, blank=True)

    ticket_email_status = models.CharField(max_length=10, choices=EMAIL_CHOICES, default=EMAIL_PENDING)
    ticket_email_attempts = models.PositiveSmallIntegerField(default=0)
    ticket_email_error = models.TextField(blank=True)
    ticket_emailed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ['-booked_at']
        indexes = [
            models.Index(fields=['status', 'confirmed_at'], name='booking_status_conf_idx'),
            models.Index(fields=['show', 'status'], name='booking_show_status_idx'),
            models.Index(fields=['user', '-booked_at'], name='booking_user_created_idx'),
            models.Index(fields=['status', 'expires_at'], name='booking_status_exp_idx'),
            models.Index(fields=['cancelled_at'], name='booking_cancelled_idx'),
            # Dashboard: every revenue / trend / ranking report filters paid bookings by confirmed_at. A partial,
            # covering index lets PostgreSQL answer them from the index alone (index-only scan).
            models.Index(fields=['confirmed_at'], name='booking_paid_cover_idx',
                         include=['status', 'total_amount', 'seat_count', 'show'],
                         condition=models.Q(confirmed_at__isnull=False)),
            models.Index(fields=['booked_at'], name='booking_booked_at_idx'),
        ]

    def __str__(self):
        return f'Booking {self.booking_id} by {self.user.username} for {self.seats_display} at {self.show.screen.theater.name}'

    @property
    def movie(self):
        return self.show.movie

    @property
    def theater(self):
        return self.show.screen.theater

    @property
    def screen(self):
        return self.show.screen

    @property
    def hold_active(self):
        return self.status == self.PENDING and self.expires_at is not None and self.expires_at > timezone.now()

    @property
    def can_download_ticket(self):
        return self.status == self.CONFIRMED

    @property
    def can_cancel(self):
        if self.status != self.CONFIRMED:
            return False
        cutoff = self.show.start_time - timedelta(hours=settings.CANCELLATION_CUTOFF_HOURS)
        return timezone.now() < cutoff

    @property
    def show_completed(self):
        """The show has finished, i.e. the customer has watched the movie."""
        return self.show.end_time <= timezone.now()


# --------------------------------------------------------------------------
# Reviews, ratings and viewing history
# --------------------------------------------------------------------------

class Review(models.Model):
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name='reviews')
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='reviews')
    booking = models.ForeignKey(Booking, null=True, blank=True, on_delete=models.SET_NULL, related_name='reviews')
    rating = models.PositiveSmallIntegerField(validators=[MinValueValidator(1), MaxValueValidator(10)])
    text = models.TextField(blank=True, max_length=2000)
    is_verified = models.BooleanField(default=False, help_text='Booked and watched this movie')
    is_edited = models.BooleanField(default=False)
    is_hidden = models.BooleanField(default=False, help_text='Hidden by a moderator; excluded from the average')
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['movie', 'user'], name='uniq_review_movie_user')]

    def __str__(self):
        return f'{self.user.username} rated {self.movie.name} {self.rating}/10'


class ReviewReport(models.Model):
    REASON_CHOICES = [
        ('spam', 'Spam or advertising'),
        ('abusive', 'Abusive or hateful'),
        ('spoiler', 'Contains spoilers'),
        ('other', 'Something else'),
    ]
    review = models.ForeignKey(Review, on_delete=models.CASCADE, related_name='reports')
    reporter = models.ForeignKey(User, on_delete=models.CASCADE, related_name='review_reports')
    reason = models.CharField(max_length=10, choices=REASON_CHOICES, default='other')
    details = models.CharField(max_length=300, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    is_resolved = models.BooleanField(default=False)

    class Meta:
        ordering = ['-created_at']
        constraints = [models.UniqueConstraint(fields=['review', 'reporter'], name='uniq_report_review_reporter')]

    def __str__(self):
        return f'Report on review {self.review_id} by {self.reporter.username}'


class RecentlyViewed(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name='recently_viewed')
    movie = models.ForeignKey(Movie, on_delete=models.CASCADE, related_name='+')
    viewed_at = models.DateTimeField(default=timezone.now)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['user', 'movie'], name='uniq_recentlyviewed_user_movie')]
        indexes = [models.Index(fields=['user', '-viewed_at'], name='recentlyviewed_user_idx')]
        verbose_name_plural = 'recently viewed'

"""Movie discovery queries (Task 1) and the "related movies" queries of the detail page (Task 3).

Everything here is plain ORM: filters become ``EXISTS`` sub-queries (no join duplication, so no
``DISTINCT``), per-movie numbers (cheapest ticket, tickets sold) are correlated sub-queries, and the
result set is only ever fetched one page at a time - no Python-side filtering or counting.
"""
from collections import Counter
from datetime import date, timedelta

from django.db.models import (Case, Count, Exists, F, IntegerField, OuterRef, Q, Subquery, Sum, Value, When)
from django.db.models import Min
from django.db.models.functions import Coalesce
from django.utils import timezone

from .models import Booking, Genre, Language, Movie, RecentlyViewed, Show, City, Theater

PAGE_SIZE = 9
RECENT_LIMIT = 10

# show-time buckets (local time, hour of day)
TIME_SLOTS = {
    'morning': ('Morning (5 AM - 12 PM)', Q(start_time__hour__gte=5, start_time__hour__lt=12)),
    'afternoon': ('Afternoon (12 - 4 PM)', Q(start_time__hour__gte=12, start_time__hour__lt=16)),
    'evening': ('Evening (4 - 8 PM)', Q(start_time__hour__gte=16, start_time__hour__lt=20)),
    'night': ('Night (8 PM - 5 AM)', Q(start_time__hour__gte=20) | Q(start_time__hour__lt=5)),
}

SORT_OPTIONS = [
    ('popularity', 'Popularity'),
    ('newest', 'Newest releases'),
    ('rating', 'Rating'),
    ('price_low', 'Ticket price: low to high'),
    ('price_high', 'Ticket price: high to low'),
]


def _parse_date(value):
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _int(value):
    return int(value) if value and str(value).isdigit() else None


def _int_list(values):
    return [int(v) for v in values if str(v).isdigit()]


class MovieFilters:
    """The validated state of the filter form (built from request.GET)."""

    def __init__(self, params):
        self.search = (params.get('search') or '').strip()
        self.genres = _int_list(params.getlist('genre'))
        self.languages = _int_list(params.getlist('language'))
        self.city = _int(params.get('city'))
        self.theater = _int(params.get('theater'))
        self.release_from = _parse_date(params.get('release_from'))
        self.release_to = _parse_date(params.get('release_to'))
        self.show_date = _parse_date(params.get('show_date'))
        slot = params.get('time')
        self.time_slot = slot if slot in TIME_SLOTS else ''
        try:
            self.min_rating = max(0.0, min(10.0, float(params.get('rating')))) if params.get('rating') else None
        except ValueError:
            self.min_rating = None
        sort = params.get('sort')
        self.sort = sort if sort in dict(SORT_OPTIONS) else 'popularity'

    @property
    def has_show_filters(self):
        return bool(self.city or self.theater or self.show_date or self.time_slot)

    @property
    def is_filtered(self):
        return bool(self.search or self.genres or self.languages or self.has_show_filters or self.release_from
                    or self.release_to or self.min_rating)


def _upcoming_shows(filters, now):
    """Upcoming shows that satisfy the show-level filters (city, theater, date, time of day)."""
    shows = Show.objects.filter(start_time__gt=now)
    if filters.city:
        shows = shows.filter(screen__theater__city_id=filters.city)
    if filters.theater:
        shows = shows.filter(screen__theater_id=filters.theater)
    if filters.show_date:
        shows = shows.filter(start_time__date=filters.show_date)
    if filters.time_slot:
        shows = shows.filter(TIME_SLOTS[filters.time_slot][1])
    return shows


def search_movies(filters):
    """Return an annotated, ordered queryset of movies matching ``filters`` (not yet evaluated)."""
    now = timezone.now()
    shows = _upcoming_shows(filters, now)

    cheapest = (shows.filter(movie=OuterRef('pk')).order_by().values('movie')
                .annotate(price=Min('price')).values('price'))
    tickets_sold = (Booking.objects.filter(show__movie=OuterRef('pk'), status=Booking.CONFIRMED)
                    .order_by().values('show__movie').annotate(total=Sum('seat_count')).values('total'))

    movies = (Movie.objects.select_related('language').prefetch_related('genres')
              .annotate(min_price=Subquery(cheapest), popularity=Coalesce(Subquery(tickets_sold), 0)))

    if filters.search:
        movies = movies.filter(name__icontains=filters.search)
    if filters.genres:
        movies = movies.filter(Exists(Movie.genres.through.objects.filter(
            movie_id=OuterRef('pk'), genre_id__in=filters.genres)))
    if filters.languages:
        movies = movies.filter(language_id__in=filters.languages)
    if filters.release_from:
        movies = movies.filter(release_date__gte=filters.release_from)
    if filters.release_to:
        movies = movies.filter(release_date__lte=filters.release_to)
    if filters.min_rating:
        movies = movies.filter(rating__gte=filters.min_rating)
    if filters.has_show_filters:
        movies = movies.filter(Exists(shows.filter(movie=OuterRef('pk'))))

    ordering = {
        'popularity': ['-popularity', '-rating', 'name'],
        'newest': ['-release_date', '-id'],
        'rating': ['-rating', '-rating_count', 'name'],
        'price_low': [F('min_price').asc(nulls_last=True), 'name'],
        'price_high': [F('min_price').desc(nulls_last=True), 'name'],
    }[filters.sort]
    return movies.order_by(*ordering)


def filter_choices():
    """Options for the filter form (small lookup tables, 4 cheap queries)."""
    return {
        'genres': Genre.objects.all(),
        'languages': Language.objects.all(),
        'cities': City.objects.all(),
        'theaters': Theater.objects.select_related('city'),
        'time_slots': [(key, label) for key, (label, _) in TIME_SLOTS.items()],
        'sort_options': SORT_OPTIONS,
        'rating_options': [5, 6, 7, 8, 9],
    }


# --------------------------------------------------------------------------
# Recommendations / related movies
# --------------------------------------------------------------------------

def _with_listing_data(queryset):
    return queryset.select_related('language').prefetch_related('genres')


def _bookable(queryset):
    return queryset.filter(Exists(Show.objects.filter(movie=OuterRef('pk'), start_time__gt=timezone.now())))


def trending_movies(limit=8, exclude=None, days=7):
    """Most tickets sold during the last ``days`` days; falls back to the best-rated movies."""
    since = timezone.now() - timedelta(days=days)
    sold = (Booking.objects.filter(show__movie=OuterRef('pk'), status=Booking.CONFIRMED, confirmed_at__gte=since)
            .order_by().values('show__movie').annotate(total=Sum('seat_count')).values('total'))
    base = Movie.objects.exclude(pk__in=exclude or [])
    trending = list(_with_listing_data(base.annotate(recent_sales=Subquery(sold)).filter(recent_sales__gt=0)
                                       .order_by('-recent_sales', '-rating')[:limit]))
    if len(trending) < limit:
        taken = [m.pk for m in trending] + list(exclude or [])
        trending += list(_with_listing_data(Movie.objects.exclude(pk__in=taken)
                                            .order_by('-rating', '-rating_count', '-release_date')[:limit - len(trending)]))
    return trending


def recently_released(limit=8, exclude=None):
    return list(_with_listing_data(
        Movie.objects.exclude(pk__in=exclude or []).filter(release_date__lte=timezone.localdate())
        .order_by('-release_date', '-id')[:limit]))


def similar_movies(movie, limit=6):
    """Movies sharing genres with ``movie`` (2 points each) and/or its language (1 point)."""
    genre_ids = list(movie.genres.values_list('id', flat=True))
    shared = Count('genres', filter=Q(genres__in=genre_ids), distinct=True)
    same_language = (Case(When(language_id=movie.language_id, then=Value(1)), default=Value(0),
                          output_field=IntegerField())
                     if movie.language_id else Value(0, output_field=IntegerField()))
    queryset = (Movie.objects.exclude(pk=movie.pk)
                .annotate(shared_genres=shared, score=F('shared_genres') * 2 + same_language)
                .filter(score__gt=0).order_by('-score', '-rating', '-release_date'))
    return list(_with_listing_data(queryset)[:limit])


def recommended_movies(user, limit=8):
    """"Recommended for You": based on the genres / language of what the user booked and recently viewed.

    Returns ``(movies, personalised)``; for visitors without any history it is the trending list.
    Booked movies weigh 3x a viewed one; movies the user already booked are not suggested again.
    """
    if not user.is_authenticated:
        return trending_movies(limit), False

    booked_ids = list(Booking.objects.filter(user=user, status=Booking.CONFIRMED)
                      .values_list('show__movie_id', flat=True).distinct())
    viewed_ids = list(RecentlyViewed.objects.filter(user=user).order_by('-viewed_at')
                      .values_list('movie_id', flat=True)[:RECENT_LIMIT])
    if not booked_ids and not viewed_ids:
        return trending_movies(limit), False

    genre_weight, language_weight = Counter(), Counter()
    for movie_ids, weight in ((booked_ids, 3), (viewed_ids, 1)):
        if not movie_ids:
            continue
        for row in (Movie.genres.through.objects.filter(movie_id__in=movie_ids)
                    .values('genre_id').annotate(n=Count('id'))):
            genre_weight[row['genre_id']] += weight * row['n']
        for row in (Movie.objects.filter(pk__in=movie_ids, language__isnull=False)
                    .values('language_id').annotate(n=Count('id'))):
            language_weight[row['language_id']] += weight * row['n']

    genre_score = Sum(Case(*[When(genres__id=gid, then=Value(w)) for gid, w in genre_weight.items()],
                           default=Value(0), output_field=IntegerField())) if genre_weight else Value(0)
    language_score = (Case(*[When(language_id=lid, then=Value(w)) for lid, w in language_weight.items()],
                           default=Value(0), output_field=IntegerField()) if language_weight else Value(0))

    queryset = _bookable(Movie.objects.exclude(pk__in=booked_ids)
                         .annotate(genre_score=genre_score, language_score=language_score)
                         .annotate(match=F('genre_score') + F('language_score'))
                         .filter(match__gt=0).order_by('-match', '-rating', '-release_date'))
    movies = list(_with_listing_data(queryset)[:limit])
    if len(movies) < limit:                                      # top up so the row is never empty
        taken = [m.pk for m in movies] + booked_ids
        movies += [m for m in trending_movies(limit, exclude=taken) if m.pk not in taken][:limit - len(movies)]
    return movies, True

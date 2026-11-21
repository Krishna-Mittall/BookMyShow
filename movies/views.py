from datetime import timedelta
from itertools import groupby

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST

from .discovery import (PAGE_SIZE, MovieFilters, filter_choices, recently_released, recommended_movies,
                        search_movies, similar_movies, trending_movies)
from .forms import ReviewForm, ReviewReportForm
from .models import Booking, Movie, RecentlyViewed, Review, ReviewReport, Seat, Show
from .seat_service import (SeatError, SeatUnavailable, active_hold, release_expired_holds, reserve_seats,
                           seat_states)


def movie_list(request):
    """Search, filter, sort and paginate movies. AJAX requests only get the results fragment."""
    filters = MovieFilters(request.GET)
    paginator = Paginator(search_movies(filters), PAGE_SIZE)
    page = paginator.get_page(request.GET.get('page'))
    query = request.GET.copy()
    query.pop('page', None)
    query.pop('partial', None)
    context = {'movies': page, 'page_obj': page, 'count': paginator.count, 'filters': filters,
               'querystring': query.urlencode()}

    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
        return render(request, 'movies/_results.html', context)

    context.update(filter_choices())
    if not filters.is_filtered and page.number == 1:
        context['recommended'], context['personalised'] = recommended_movies(request.user)
    return render(request, 'movies/movie_list.html', context)


def watched_booking(user, movie):
    """A confirmed booking of ``user`` for a show of ``movie`` that has already finished (or None)."""
    if not user.is_authenticated:
        return None
    cutoff = timezone.now() - timedelta(minutes=movie.duration_minutes)
    return (Booking.objects.filter(user=user, status=Booking.CONFIRMED, show__movie=movie,
                                   show__start_time__lte=cutoff).order_by('-show__start_time').first())


def movie_detail(request, movie_id):
    movie = get_object_or_404(
        Movie.objects.select_related('language').prefetch_related('genres', 'cast_members', 'posters'), pk=movie_id)
    if request.user.is_authenticated:
        RecentlyViewed.objects.update_or_create(user=request.user, movie=movie,
                                                defaults={'viewed_at': timezone.now()})

    reviews = movie.reviews.filter(is_hidden=False).select_related('user')
    my_review = (movie.reviews.filter(user=request.user).first() if request.user.is_authenticated else None)
    review_page = Paginator(reviews, 8).get_page(request.GET.get('rp'))
    reported = set()
    if request.user.is_authenticated:
        reported = set(ReviewReport.objects.filter(reporter=request.user, review__movie=movie)
                       .values_list('review_id', flat=True))

    can_review = watched_booking(request.user, movie) is not None
    upcoming = movie.shows.filter(start_time__gt=timezone.now())
    return render(request, 'movies/movie_detail.html', {
        'movie': movie,
        'poster_list': list(movie.posters.all()),
        'reviews': review_page, 'my_review': my_review, 'reported': reported,
        'can_review': can_review,
        'review_form': ReviewForm(instance=my_review) if (can_review or my_review) else None,
        'report_form': ReviewReportForm(),
        'has_shows': upcoming.exists(),
        'similar': similar_movies(movie),
        'trending': trending_movies(6, exclude=[movie.pk]),
        'recent': recently_released(6, exclude=[movie.pk]),
    })


@login_required(login_url='/login/')
@require_POST
def review_save(request, movie_id):
    """Create or edit the user's review. Only customers who booked *and watched* the movie may rate it."""
    movie = get_object_or_404(Movie, pk=movie_id)
    existing = Review.objects.filter(movie=movie, user=request.user).first()
    booking = watched_booking(request.user, movie)
    if booking is None and existing is None:
        messages.error(request, 'You can rate and review a movie only after you have booked and watched it.')
        return redirect(f"{redirect_url('movie_detail', movie.pk)}#reviews")
    form = ReviewForm(request.POST, instance=existing)
    if form.is_valid():
        review = form.save(commit=False)
        review.movie, review.user = movie, request.user
        if existing is None:
            review.booking = booking
            review.is_verified = True
        else:
            review.is_edited = True
        review.save()
        messages.success(request, 'Your review was updated.' if existing else 'Thanks for your review!')
    else:
        messages.error(request, 'Please give a rating between 1 and 10 (review text up to 2000 characters).')
    return redirect(f"{redirect_url('movie_detail', movie.pk)}#reviews")


@login_required(login_url='/login/')
@require_POST
def review_report(request, review_id):
    review = get_object_or_404(Review.objects.select_related('movie'), pk=review_id, is_hidden=False)
    url = f"{redirect_url('movie_detail', review.movie_id)}#reviews"
    if review.user_id == request.user.id:
        messages.error(request, 'You cannot report your own review.')
        return redirect(url)
    form = ReviewReportForm(request.POST)
    if form.is_valid():
        _, created = ReviewReport.objects.get_or_create(
            review=review, reporter=request.user, defaults=form.cleaned_data)
        messages.success(request, 'Thanks - our moderators will take a look.' if created
                         else 'You have already reported this review.')
    else:
        messages.error(request, 'Could not submit the report.')
    return redirect(url)


def redirect_url(name, *args):
    from django.urls import reverse
    return reverse(name, args=args)


def theater_list(request, movie_id):
    movie = get_object_or_404(Movie, id=movie_id)
    now = timezone.now()
    shows = (Show.objects.filter(movie=movie, start_time__gt=now)
             .select_related('screen__theater__city')
             .annotate(available=Count('seats', filter=Q(seats__status=Seat.AVAILABLE)))
             .order_by('screen__theater__name', 'start_time'))

    # city + date filters (both optional)
    cities = sorted({show.screen.theater.city for show in shows}, key=lambda c: c.name)
    city_id = request.GET.get('city')
    if city_id and city_id.isdigit():
        shows = shows.filter(screen__theater__city_id=int(city_id))
    dates = sorted({timezone.localtime(show.start_time).date() for show in shows})
    selected_date = None
    date_param = request.GET.get('date')
    if date_param:
        selected_date = next((d for d in dates if d.isoformat() == date_param), None)
    if selected_date is None and dates:
        selected_date = dates[0]

    day_shows = [show for show in shows if timezone.localtime(show.start_time).date() == selected_date]
    theaters = []
    for theater, items in groupby(day_shows, key=lambda show: show.screen.theater):
        theaters.append({'theater': theater, 'shows': list(items)})

    return render(request, 'movies/theater_list.html', {
        'movie': movie, 'theaters': theaters, 'cities': cities, 'dates': dates, 'selected_date': selected_date,
        'selected_city': int(city_id) if city_id and city_id.isdigit() else None,
    })


@login_required(login_url='/login/')
def book_seats(request, show_id):
    show = get_object_or_404(Show.objects.select_related('movie', 'screen__theater__city'), id=show_id)
    if show.start_time <= timezone.now():
        messages.error(request, 'This show has already started.')
        return redirect('theater_list', movie_id=show.movie_id)

    if request.method == 'POST':
        try:
            booking = reserve_seats(request.user, show, request.POST.getlist('seats'))
        except SeatUnavailable as exc:
            messages.error(request, str(exc))
        except SeatError as exc:
            messages.error(request, str(exc))
        else:
            return redirect('checkout', booking_id=booking.booking_id)
        return redirect('book_seats', show_id=show.id)

    release_expired_holds(show)
    hold = active_hold(request.user, show)
    rows = [(row, list(items)) for row, items in
            groupby(seat_states(show, request.user), key=lambda pair: pair[0].row)]
    return render(request, 'movies/seat_selection.html', {
        'show': show, 'theaters': show, 'rows': rows, 'hold': hold,
        'hold_seconds': int((hold.expires_at - timezone.now()).total_seconds()) if hold else None,
        'total_seats': show.total_seats,
    })


def seat_status(request, show_id):
    """JSON used by the seat map to refresh availability every few seconds."""
    show = get_object_or_404(Show, id=show_id)
    release_expired_holds(show)
    states = seat_states(show, request.user)
    hold = active_hold(request.user, show)
    counts = {'available': 0, 'reserved': 0, 'booked': 0, 'mine': 0}
    for _, state in states:
        counts[state] += 1
    response = JsonResponse({
        'seats': {str(seat.id): state for seat, state in states},
        'counts': counts,
        'hold_seconds': max(int((hold.expires_at - timezone.now()).total_seconds()), 0) if hold else None,
    })
    response['Cache-Control'] = 'no-store'
    return response

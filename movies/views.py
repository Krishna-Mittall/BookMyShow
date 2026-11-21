from itertools import groupby

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Count, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from .models import Movie, Seat, Show
from .seat_service import (SeatError, SeatUnavailable, active_hold, release_expired_holds, reserve_seats,
                           seat_states)


def movie_list(request):
    search_query = request.GET.get('search')
    if search_query:
        movies = Movie.objects.filter(name__icontains=search_query)
    else:
        movies = Movie.objects.all()
    return render(request, 'movies/movie_list.html', {'movies': movies})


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

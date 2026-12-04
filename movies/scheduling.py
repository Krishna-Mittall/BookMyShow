"""Keeps the show timetable ahead of today.

Show schedules are normally entered by an administrator in the Django admin. For a demo or a training
deployment nobody wants to type new shows every week, so ``extend_shows`` repeats each screen's most
recent weekly timetable for the coming days (same movie, time and price as the same weekday last week).
It never touches existing shows and never creates a clash on a screen.
"""
from datetime import datetime, timedelta

from django.db.models import Max
from django.utils import timezone

from .models import Screen, Seat, Show, row_label


def extend_shows(days_ahead=21, now=None):
    """Create shows up to ``days_ahead`` days from today. Returns the number of shows created."""
    tz = timezone.get_current_timezone()
    now = now or timezone.now()
    today = timezone.localtime(now, tz).date()
    horizon = today + timedelta(days=days_ahead)
    created_shows, created = [], 0

    last_by_screen = dict(Show.objects.values_list('screen_id').annotate(last=Max('start_time')))
    screens = Screen.objects.in_bulk(list(last_by_screen))
    for screen_id, last in last_by_screen.items():
        screen = screens[screen_id]
        last_day = timezone.localtime(last, tz).date()
        if last_day >= horizon:
            continue
        # the template week: the 7 days up to the last scheduled day
        week_start = datetime.combine(last_day - timedelta(days=6), datetime.min.time())
        template = list(Show.objects.filter(screen=screen, start_time__gte=timezone.make_aware(week_start, tz))
                        .select_related('movie').order_by('start_time'))
        by_weekday = {}
        for show in template:
            local = timezone.localtime(show.start_time, tz)
            by_weekday.setdefault(local.weekday(), []).append((local.time(), show.movie, show.price))
        if not by_weekday:
            continue
        day = max(last_day + timedelta(days=1), today)
        while day <= horizon:
            for slot, movie, price in by_weekday.get(day.weekday(), []):
                if movie.release_date > day:
                    continue
                start = timezone.make_aware(datetime.combine(day, slot), tz)
                if start <= now:
                    continue
                created_shows.append(Show(movie=movie, screen=screen, start_time=start, price=price,
                                          total_seats=screen.rows * screen.seats_per_row))
            day += timedelta(days=1)

    if created_shows:
        Show.objects.bulk_create(created_shows, batch_size=1000)
        new = Show.objects.filter(start_time__gt=now, seats__isnull=True).select_related('screen')
        seats = [Seat(show=show, seat_number=f'{row_label(r)}{n}', row=row_label(r), number=n)
                 for show in new
                 for r in range(show.screen.rows) for n in range(1, show.screen.seats_per_row + 1)]
        Seat.objects.bulk_create(seats, batch_size=5000)
        created = len(created_shows)
    return created

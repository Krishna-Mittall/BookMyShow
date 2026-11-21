"""All dashboard numbers. Every report is a single GROUP BY query done by the database (Sum / Count / Trunc),
never a Python loop over bookings, so the cost depends on the index scan and not on the number of rows returned.

Definitions
-----------
* Revenue / bookings / tickets  - bookings with status ``confirmed`` (paid, not cancelled), counted on the day the
  payment was verified (``confirmed_at``). A booking cancelled later is refunded and drops out of revenue.
* Occupancy                     - tickets sold / seats available, for the shows that *started* in the range.
* Cancellation rate             - of the bookings paid in the range, the share that was cancelled afterwards.
"""
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal

from django.contrib.auth.models import User
from django.db.models import Count, DecimalField, F, IntegerField, Q, Sum, Value
from django.db.models.functions import Coalesce, ExtractHour, TruncDay, TruncMonth, TruncWeek, TruncYear
from django.utils import timezone

from movies.models import Booking, Movie, Show, Theater
from payments.models import Refund

from .ranges import period_label, period_starts, truncate

ZERO = Decimal('0')
MONEY = DecimalField(max_digits=14, decimal_places=2)
TRUNC = {'day': TruncDay, 'week': TruncWeek, 'month': TruncMonth, 'year': TruncYear}


def _sum(field):
    return Coalesce(Sum(field), Value(0), output_field=MONEY if field == 'total_amount' else IntegerField())


def _day(value):
    """Trunc* returns an aware datetime on PostgreSQL; we want the local calendar day."""
    if isinstance(value, datetime):
        return timezone.localtime(value).date() if timezone.is_aware(value) else value.date()
    return value


def sold(rng):
    """Paid, still valid bookings whose payment was verified inside the range."""
    return Booking.objects.filter(status=Booking.CONFIRMED, confirmed_at__gte=rng.start_dt, confirmed_at__lt=rng.end_dt)


# ------------------------------------------------------------------------------------------------
# Headline numbers
# ------------------------------------------------------------------------------------------------

def headline(rng):
    data = sold(rng).aggregate(revenue=_sum('total_amount'), bookings=Count('*'), tickets=_sum('seat_count'))
    data['avg_order'] = (data['revenue'] / data['bookings']) if data['bookings'] else ZERO
    data['new_users'] = User.objects.filter(date_joined__gte=rng.start_dt, date_joined__lt=rng.end_dt).count()
    return data


def revenue_tiles(now=None):
    """Revenue today / this week / this month / this year, whatever range is selected - one query."""
    now = timezone.localtime(now or timezone.now())
    today = now.date()
    bounds = {
        'today': today,
        'week': truncate(today, 'week'),
        'month': truncate(today, 'month'),
        'year': truncate(today, 'year'),
    }
    from .ranges import _local_midnight
    starts = {key: _local_midnight(day) for key, day in bounds.items()}
    qs = Booking.objects.filter(status=Booking.CONFIRMED, confirmed_at__gte=min(starts.values()))
    return qs.aggregate(**{
        key: Coalesce(Sum('total_amount', filter=Q(confirmed_at__gte=start)), Value(0), output_field=MONEY)
        for key, start in starts.items()})


# ------------------------------------------------------------------------------------------------
# Revenue and booking trend (daily / weekly / monthly / yearly)
# ------------------------------------------------------------------------------------------------

def trend_queryset(rng):
    tz = timezone.get_current_timezone()
    return (sold(rng).annotate(period=TRUNC[rng.group]('confirmed_at', tzinfo=tz)).values('period')
            .annotate(revenue=_sum('total_amount'), bookings=Count('*'), tickets=_sum('seat_count')).order_by('period'))


def trend(rng):
    rows = trend_queryset(rng)
    by_period = {_day(r['period']): r for r in rows}
    out = []
    for day in period_starts(rng):
        r = by_period.get(day)
        out.append({'period': day, 'label': period_label(day, rng.group), 'revenue': r['revenue'] if r else ZERO,
                    'bookings': r['bookings'] if r else 0, 'tickets': r['tickets'] if r else 0})
    return out


# ------------------------------------------------------------------------------------------------
# Peak hours
# ------------------------------------------------------------------------------------------------

def peak_hours(rng):
    """Bookings per hour of the day (when customers pay) and tickets per show start hour (when they watch)."""
    tz = timezone.get_current_timezone()
    booked = {r['hour']: r for r in sold(rng).annotate(hour=ExtractHour('confirmed_at', tzinfo=tz)).values('hour')
              .annotate(bookings=Count('*'), tickets=_sum('seat_count'))}
    watched = {r['hour']: r for r in sold(rng).annotate(hour=ExtractHour('show__start_time', tzinfo=tz)).values('hour')
               .annotate(tickets=_sum('seat_count'))}
    return [{'hour': h, 'label': f'{h:02d}:00',
             'bookings': booked[h]['bookings'] if h in booked else 0,
             'tickets_booked': booked[h]['tickets'] if h in booked else 0,
             'tickets_for_shows': watched[h]['tickets'] if h in watched else 0} for h in range(24)]


# ------------------------------------------------------------------------------------------------
# Movies and theaters
# ------------------------------------------------------------------------------------------------

def top_movies(rng, limit=10):
    rows = list(sold(rng).values('show__movie_id').annotate(tickets=_sum('seat_count'), bookings=Count('*'),
                                                          revenue=_sum('total_amount'))
                .order_by('-tickets', 'show__movie_id')[:limit])
    names = dict(Movie.objects.filter(pk__in=[r['show__movie_id'] for r in rows]).values_list('pk', 'name'))
    return [{'movie_id': r['show__movie_id'], 'name': names.get(r['show__movie_id'], '?'), 'tickets': r['tickets'],
             'bookings': r['bookings'], 'revenue': r['revenue']} for r in rows]


def occupancy_by_theater(rng, now=None):
    """Seats sold / seats offered, for shows that have started inside the range (future shows are not yet 'full')."""
    now = now or timezone.now()
    end = min(rng.end_dt, now)
    if end <= rng.start_dt:
        return {}
    window = {'start_time__gte': rng.start_dt, 'start_time__lt': end}
    capacity = Show.objects.filter(**window).values('screen__theater_id').annotate(shows=Count('*'), seats=_sum('total_seats'))
    tickets = (Booking.objects.filter(status=Booking.CONFIRMED, show__start_time__gte=rng.start_dt, show__start_time__lt=end)
               .values('show__screen__theater_id').annotate(tickets=_sum('seat_count')))
    sold_by = {r['show__screen__theater_id']: r['tickets'] for r in tickets}
    out = {}
    for r in capacity:
        tid = r['screen__theater_id']
        seats, tix = r['seats'], sold_by.get(tid, 0)
        out[tid] = {'shows': r['shows'], 'seats': seats, 'tickets': tix,
                    'occupancy': round(100 * tix / seats, 1) if seats else 0.0}
    return out


def theater_performance(rng, limit=10, now=None):
    """Top theaters by revenue (with their occupancy) and the full occupancy ranking."""
    revenue_rows = {r['show__screen__theater_id']: r for r in
                    sold(rng).values('show__screen__theater_id').annotate(tickets=_sum('seat_count'), bookings=Count('*'),
                                                                        revenue=_sum('total_amount'))}
    occupancy = occupancy_by_theater(rng, now)
    ids = set(revenue_rows) | set(occupancy)
    meta = {t.pk: t for t in Theater.objects.filter(pk__in=ids).select_related('city')}
    rows = []
    for tid in ids:
        rev, occ, theater = revenue_rows.get(tid), occupancy.get(tid), meta.get(tid)
        rows.append({'theater_id': tid, 'name': theater.name if theater else '?', 'city': theater.city.name if theater else '',
                     'revenue': rev['revenue'] if rev else ZERO, 'tickets': rev['tickets'] if rev else 0,
                     'bookings': rev['bookings'] if rev else 0, 'shows': occ['shows'] if occ else 0,
                     'seats': occ['seats'] if occ else 0, 'tickets_for_shows': occ['tickets'] if occ else 0,
                     'occupancy': occ['occupancy'] if occ else None})
    top = sorted(rows, key=lambda r: (-r['revenue'], r['theater_id']))[:limit]
    by_occupancy = sorted((r for r in rows if r['occupancy'] is not None), key=lambda r: (-r['occupancy'], r['theater_id']))
    return {'top': top, 'occupancy': by_occupancy[:20]}


# ------------------------------------------------------------------------------------------------
# Cancellations, refunds, abandoned bookings
# ------------------------------------------------------------------------------------------------

def cancellations(rng):
    paid = Booking.objects.filter(confirmed_at__gte=rng.start_dt, confirmed_at__lt=rng.end_dt,
                                  status__in=[Booking.CONFIRMED, Booking.CANCELLED])
    cohort = paid.aggregate(paid=Count('*'), cancelled=Count('status', filter=Q(status=Booking.CANCELLED)),
                            cancelled_tickets=_sum_if('seat_count', Q(status=Booking.CANCELLED)),
                            cancelled_amount=_sum_if('total_amount', Q(status=Booking.CANCELLED)))
    cohort['rate'] = round(100 * cohort['cancelled'] / cohort['paid'], 1) if cohort['paid'] else 0.0

    refunds = {r['status']: r for r in Refund.objects.filter(created_at__gte=rng.start_dt, created_at__lt=rng.end_dt)
               .values('status').annotate(count=Count('*'), amount=_sum('amount'))}
    refund_rows = [{'status': label, 'count': refunds[key]['count'] if key in refunds else 0,
                    'amount': refunds[key]['amount'] if key in refunds else ZERO}
                   for key, label in Refund.STATUS_CHOICES]

    funnel = {r['status']: r['count'] for r in Booking.objects.filter(
        booked_at__gte=rng.start_dt, booked_at__lt=rng.end_dt, confirmed_at__isnull=True).values('status').annotate(count=Count('*'))}
    unpaid = [{'status': label, 'count': funnel.get(key, 0)} for key, label in Booking.STATUS_CHOICES
              if key != Booking.CONFIRMED]
    return {**cohort, 'refunds': refund_rows, 'refund_total': sum((r['amount'] for r in refund_rows), ZERO),
            'unpaid': unpaid}


def _sum_if(field, condition):
    return Coalesce(Sum(field, filter=condition), Value(0), output_field=MONEY if field == 'total_amount' else IntegerField())


# ------------------------------------------------------------------------------------------------
# User growth
# ------------------------------------------------------------------------------------------------

def user_growth(rng):
    tz = timezone.get_current_timezone()
    rows = (User.objects.filter(date_joined__gte=rng.start_dt, date_joined__lt=rng.end_dt)
            .annotate(period=TRUNC[rng.group]('date_joined', tzinfo=tz)).values('period')
            .annotate(new=Count('*')).order_by('period'))
    by_period = {_day(r['period']): r['new'] for r in rows}
    running = User.objects.filter(date_joined__lt=rng.start_dt).count()
    out = []
    for day in period_starts(rng):
        new = by_period.get(day, 0)
        running += new
        out.append({'period': day, 'label': period_label(day, rng.group), 'new': new, 'total': running})
    return out


# ------------------------------------------------------------------------------------------------

def build_dashboard(rng, now=None):
    """Everything the dashboard page shows."""
    return {
        'headline': headline(rng),
        'tiles': revenue_tiles(now),
        'trend': trend(rng),
        'peak_hours': peak_hours(rng),
        'movies': top_movies(rng),
        'theaters': theater_performance(rng, now=now),
        'cancellations': cancellations(rng),
        'users': user_growth(rng),
    }

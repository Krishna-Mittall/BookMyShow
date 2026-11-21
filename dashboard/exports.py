"""CSV exports. Rows are produced lazily and streamed, so even the 100,000+ row bookings export keeps memory flat."""
import csv

from django.http import StreamingHttpResponse

from movies.models import Booking

from . import reports

_FORMULA_PREFIXES = ('=', '+', '-', '@', '\t', '\r')


def safe(value):
    """Neutralise spreadsheet formula injection (usernames / titles are user supplied)."""
    if isinstance(value, str) and value.startswith(_FORMULA_PREFIXES):
        return "'" + value
    return value


class _Echo:
    def write(self, value):
        return value


def stream_csv(filename, header, rows):
    writer = csv.writer(_Echo())

    def generate():
        yield '﻿'                                   # BOM so Excel reads UTF-8 (rupee sign, names)
        yield writer.writerow(header)
        for row in rows:
            yield writer.writerow([safe(c) for c in row])

    response = StreamingHttpResponse(generate(), content_type='text/csv; charset=utf-8')
    response['Content-Disposition'] = f'attachment; filename="{filename}"'
    response['Cache-Control'] = 'no-store'
    return response


# Each export: (header, row generator factory taking the DateRange)

def _revenue(rng):
    return (['Period', 'Revenue (INR)', 'Bookings', 'Tickets'],
            ([r['period'].isoformat(), r['revenue'], r['bookings'], r['tickets']] for r in reports.trend(rng)))


def _movies(rng):
    return (['Movie', 'Tickets', 'Bookings', 'Revenue (INR)'],
            ([r['name'], r['tickets'], r['bookings'], r['revenue']] for r in reports.top_movies(rng, limit=1000)))


def _theaters(rng):
    data = reports.theater_performance(rng, limit=1000)
    return (['Theater', 'City', 'Revenue (INR)', 'Tickets sold', 'Bookings', 'Shows held', 'Seats offered',
             'Tickets for those shows', 'Occupancy %'],
            ([r['name'], r['city'], r['revenue'], r['tickets'], r['bookings'], r['shows'], r['seats'],
              r['tickets_for_shows'], '' if r['occupancy'] is None else r['occupancy']] for r in data['top']))


def _peak_hours(rng):
    return (['Hour', 'Bookings made', 'Tickets booked', 'Tickets for shows starting this hour'],
            ([r['label'], r['bookings'], r['tickets_booked'], r['tickets_for_shows']] for r in reports.peak_hours(rng)))


def _cancellations(rng):
    c = reports.cancellations(rng)
    rows = [['Bookings paid in range', c['paid']], ['Cancelled after payment', c['cancelled']],
            ['Cancellation rate %', c['rate']], ['Cancelled tickets', c['cancelled_tickets']],
            ['Cancelled amount (INR)', c['cancelled_amount']]]
    rows += [[f'Refunds {r["status"].lower()} (count)', r['count']] for r in c['refunds']]
    rows += [[f'Refunds {r["status"].lower()} (INR)', r['amount']] for r in c['refunds']]
    rows += [[f'Unpaid bookings - {r["status"].lower()}', r['count']] for r in c['unpaid']]
    return ['Metric', 'Value'], iter(rows)


def _users(rng):
    return (['Period', 'New users', 'Total users'],
            ([r['period'].isoformat(), r['new'], r['total']] for r in reports.user_growth(rng)))


def _bookings(rng):
    """Every confirmed booking in the range, straight from the database in chunks (no model instances)."""
    qs = (Booking.objects.filter(status=Booking.CONFIRMED, confirmed_at__gte=rng.start_dt, confirmed_at__lt=rng.end_dt)
          .order_by('confirmed_at', 'id')
          .values_list('booking_id', 'confirmed_at', 'user__username', 'show__movie__name', 'show__screen__theater__name',
                       'show__screen__name', 'show__start_time', 'seats_display', 'seat_count', 'total_amount'))

    def rows():
        for r in qs.iterator(chunk_size=2000):
            yield [r[0], r[1].astimezone().strftime('%Y-%m-%d %H:%M'), *r[2:6], r[6].astimezone().strftime('%Y-%m-%d %H:%M'), *r[7:]]
    return (['Booking ID', 'Paid at', 'User', 'Movie', 'Theater', 'Screen', 'Show time', 'Seats', 'Tickets', 'Amount (INR)'],
            rows())


EXPORTS = {
    'revenue': _revenue, 'movies': _movies, 'theaters': _theaters, 'peak-hours': _peak_hours,
    'cancellations': _cancellations, 'users': _users, 'bookings': _bookings,
}
EXPORT_LABELS = [('revenue', 'Revenue by period'), ('bookings', 'All bookings (detailed)'), ('movies', 'Most booked movies'),
                 ('theaters', 'Theater performance & occupancy'), ('peak-hours', 'Peak hours'),
                 ('cancellations', 'Cancellations & refunds'), ('users', 'User growth')]

import csv
import io
from datetime import date, datetime, timedelta
from decimal import Decimal
from zoneinfo import ZoneInfo

from django.contrib.auth.models import Group, Permission, User
from django.db import connection
from django.test import TestCase
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from bookmyseat.testing import make_booking, make_movie, make_screen, make_user
from dashboard import reports
from dashboard.exports import safe
from dashboard.ranges import DateRange, auto_group, parse_range, period_starts
from movies.models import Booking, Show
from payments.models import Payment, Refund

IST = ZoneInfo('Asia/Kolkata')
TODAY = date(2026, 11, 18)          # a Wednesday


def ist(y, m, d, h=12, mi=0):
    return datetime(y, m, d, h, mi, tzinfo=IST)


def rng(start, end, group='day'):
    return DateRange(start=start, end=end, group=group)


class RangeTests(TestCase):
    def test_default_is_last_30_days(self):
        r = parse_range({}, today=TODAY)
        self.assertEqual((r.start, r.end, r.group, r.preset), (date(2026, 10, 20), TODAY, 'day', '30d'))

    def test_presets(self):
        cases = {'today': (TODAY, TODAY), '7d': (date(2026, 11, 12), TODAY), 'this_month': (date(2026, 11, 1), TODAY),
                 'last_month': (date(2026, 10, 1), date(2026, 10, 31)), 'this_year': (date(2026, 1, 1), TODAY),
                 '365d': (date(2025, 11, 19), TODAY)}
        for key, expected in cases.items():
            r = parse_range({'range': key}, today=TODAY)
            self.assertEqual((r.start, r.end), expected, key)

    def test_custom_range_overrides_preset_and_end_is_inclusive(self):
        r = parse_range({'range': '7d', 'start': '2026-01-01', 'end': '2026-01-31'}, today=TODAY)
        self.assertEqual((r.start, r.end, r.days, r.preset), (date(2026, 1, 1), date(2026, 1, 31), 31, ''))
        self.assertEqual(r.start_dt, ist(2026, 1, 1, 0))
        self.assertEqual(r.end_dt, ist(2026, 2, 1, 0))                 # exclusive bound = midnight after the last day

    def test_bad_input_falls_back_with_a_message(self):
        for params in ({'start': 'x', 'end': '2026-01-01'}, {'start': '2026-02-01', 'end': '2026-01-01'},
                       {'start': '2000-01-01', 'end': '2026-01-01'}, {'start': '2026-01-01'}):
            r = parse_range(params, today=TODAY)
            self.assertEqual(len(r.errors), 1, params)
            self.assertEqual(r.preset, '30d')

    def test_group_is_validated_and_auto_picked(self):
        self.assertEqual(parse_range({'group': 'month'}, today=TODAY).group, 'month')
        self.assertEqual(parse_range({'group': 'bogus'}, today=TODAY).group, 'day')
        self.assertEqual([auto_group(n) for n in (7, 90, 400, 2000)], ['day', 'week', 'month', 'year'])

    def test_period_starts_cover_the_range(self):
        self.assertEqual(len(period_starts(rng(date(2026, 11, 1), date(2026, 11, 3)))), 3)
        weeks = period_starts(rng(date(2026, 11, 4), date(2026, 11, 18), 'week'))      # Wed .. Wed
        self.assertEqual(weeks, [date(2026, 11, 2), date(2026, 11, 9), date(2026, 11, 16)])
        self.assertEqual(period_starts(rng(date(2026, 11, 20), date(2027, 2, 2), 'month')),
                         [date(2026, 11, 1), date(2026, 12, 1), date(2027, 1, 1), date(2027, 2, 1)])
        self.assertEqual(period_starts(rng(date(2025, 6, 1), date(2026, 6, 1), 'year')), [date(2025, 1, 1), date(2026, 1, 1)])


class ReportData(TestCase):
    """Two theaters, three movies, a known set of bookings."""

    @classmethod
    def setUpTestData(cls):
        cls.a_screen = make_screen('Gwalior', 'PVR', rows=2, seats_per_row=5)       # 10 seats
        cls.b_screen = make_screen('Delhi', 'INOX', rows=2, seats_per_row=10)       # 20 seats
        cls.m1, cls.m2, cls.m3 = make_movie('Alpha'), make_movie('Beta'), make_movie('Gamma')
        cls.u1, cls.u2 = make_user('u1'), make_user('u2')

    def show(self, movie, screen, when, price=100):
        return Show.objects.create(movie=movie, screen=screen, start_time=when, price=price)

    def book(self, user, show, seats, paid_at, status='confirmed', **kw):
        b = make_booking(user, show, seats=seats, status=status, confirmed_at=paid_at)
        if status == 'cancelled':
            Booking.objects.filter(pk=b.pk).update(confirmed_at=paid_at, cancelled_at=paid_at + timedelta(hours=1))
        return b


class ReportTests(ReportData):
    def setUp(self):
        self.s1 = self.show(self.m1, self.a_screen, ist(2026, 11, 10, 18), price=100)
        self.s2 = self.show(self.m2, self.b_screen, ist(2026, 11, 11, 21), price=200)
        self.s3 = self.show(self.m1, self.a_screen, ist(2026, 11, 12, 9), price=100)
        self.book(self.u1, self.s1, 2, ist(2026, 11, 9, 10))             # 200
        self.book(self.u2, self.s1, 3, ist(2026, 11, 9, 23, 30))         # 300  (late evening IST)
        self.book(self.u1, self.s2, 4, ist(2026, 11, 10, 0, 30))         # 800  (just after midnight IST)
        self.book(self.u2, self.s3, 1, ist(2026, 11, 11, 15))            # 100
        self.book(self.u2, self.s2, 5, ist(2026, 11, 11, 16), status='cancelled')   # 1000, refunded - not revenue
        make_booking(self.u1, self.s3, seats=2, status='pending')                    # never paid
        self.range = rng(date(2026, 11, 9), date(2026, 11, 12))

    def test_headline_counts_only_confirmed_bookings(self):
        h = reports.headline(self.range)
        self.assertEqual((h['revenue'], h['bookings'], h['tickets']), (Decimal('1400.00'), 4, 10))
        self.assertEqual(h['avg_order'], Decimal('350'))

    def test_range_boundaries_use_local_days(self):
        # 30 min after midnight IST on the 10th belongs to the 10th, not the 9th
        day = reports.headline(rng(date(2026, 11, 10), date(2026, 11, 10)))
        self.assertEqual((day['revenue'], day['bookings']), (Decimal('800.00'), 1))
        self.assertEqual(reports.headline(rng(date(2026, 11, 9), date(2026, 11, 9)))['revenue'], Decimal('500.00'))
        self.assertEqual(reports.headline(rng(date(2026, 11, 13), date(2026, 11, 20)))['bookings'], 0)

    def test_daily_trend_fills_gaps_and_sums(self):
        t = reports.trend(rng(date(2026, 11, 8), date(2026, 11, 12)))
        self.assertEqual([(r['period'].day, r['revenue'], r['bookings'], r['tickets']) for r in t],
                         [(8, 0, 0, 0), (9, 500, 2, 5), (10, 800, 1, 4), (11, 100, 1, 1), (12, 0, 0, 0)])
        self.assertEqual(t[1]['label'], '09 Nov')

    def test_weekly_monthly_yearly_grouping(self):
        wk = reports.trend(rng(date(2026, 11, 1), date(2026, 11, 15), 'week'))
        self.assertEqual([(r['period'], r['revenue']) for r in wk],
                         [(date(2026, 10, 26), 0), (date(2026, 11, 2), 0), (date(2026, 11, 9), 1400)])
        mo = reports.trend(rng(date(2026, 10, 1), date(2026, 12, 31), 'month'))
        self.assertEqual([(r['label'], r['revenue']) for r in mo], [('Oct 2026', 0), ('Nov 2026', 1400), ('Dec 2026', 0)])
        yr = reports.trend(rng(date(2025, 1, 1), date(2026, 12, 31), 'year'))
        self.assertEqual([(r['label'], r['revenue']) for r in yr], [('2025', 0), ('2026', 1400)])

    def test_revenue_tiles(self):
        now = ist(2026, 11, 11, 18)
        Booking.objects.all().delete()
        for when, amount in ((ist(2026, 11, 11, 9), 1), (ist(2026, 11, 9, 9), 2), (ist(2026, 11, 3, 9), 3),
                             (ist(2026, 10, 30, 9), 4), (ist(2025, 12, 30, 9), 5)):
            make_booking(self.u1, self.s1, seats=amount, confirmed_at=when)         # price 100 per ticket
        tiles = reports.revenue_tiles(now)
        # today = Wed 11th; week since Mon 9th; month since 1st; year since 1 Jan
        self.assertEqual((tiles['today'], tiles['week'], tiles['month'], tiles['year']), (100, 300, 600, 1000))

    def test_top_movies_ranked_by_tickets(self):
        top = reports.top_movies(self.range)
        self.assertEqual([(m['name'], m['tickets'], m['bookings'], m['revenue']) for m in top],
                         [('Alpha', 6, 3, Decimal('600.00')), ('Beta', 4, 1, Decimal('800.00'))])
        self.assertEqual(len(reports.top_movies(self.range, limit=1)), 1)

    def test_theater_revenue_and_occupancy(self):
        data = reports.theater_performance(self.range, now=ist(2026, 11, 20))
        top = {t['name']: t for t in data['top']}
        self.assertEqual((top['PVR']['revenue'], top['PVR']['tickets'], top['PVR']['shows']), (Decimal('600.00'), 6, 2))
        self.assertEqual((top['INOX']['revenue'], top['INOX']['tickets'], top['INOX']['shows']), (Decimal('800.00'), 4, 1))
        self.assertEqual([t['name'] for t in data['top']], ['INOX', 'PVR'])                      # by revenue
        # PVR: 2 shows x 10 seats = 20 seats, 6 tickets -> 30.0 %; INOX: 1 show x 20 seats, 4 tickets -> 20.0 %
        self.assertEqual((top['PVR']['seats'], top['PVR']['occupancy']), (20, 30.0))
        self.assertEqual((top['INOX']['seats'], top['INOX']['occupancy']), (20, 20.0))
        self.assertEqual([t['name'] for t in data['occupancy']], ['PVR', 'INOX'])               # by occupancy

    def test_occupancy_ignores_shows_that_have_not_started_yet(self):
        occ = reports.occupancy_by_theater(self.range, now=ist(2026, 11, 11, 0))
        self.assertEqual(sum(v['shows'] for v in occ.values()), 1)                              # only s1 started
        self.assertEqual(reports.occupancy_by_theater(self.range, now=ist(2026, 11, 1)), {})

    def test_peak_hours(self):
        hours = reports.peak_hours(self.range)
        self.assertEqual(len(hours), 24)
        self.assertEqual((hours[10]['bookings'], hours[23]['bookings'], hours[0]['bookings'], hours[15]['bookings']), (1, 1, 1, 1))
        self.assertEqual(hours[23]['tickets_booked'], 3)
        self.assertEqual((hours[18]['tickets_for_shows'], hours[21]['tickets_for_shows'], hours[9]['tickets_for_shows']), (5, 4, 1))

    def test_cancellation_stats(self):
        pay = Payment.objects.create(booking=Booking.objects.get(status='cancelled'), razorpay_order_id='o1',
                                     razorpay_payment_id='p1', amount=1000, status='refunded')
        Refund.objects.create(payment=pay, amount=1000, status='processed')
        Refund.objects.create(payment=pay, amount=50, status='pending')
        c = reports.cancellations(self.range)
        self.assertEqual((c['paid'], c['cancelled'], c['rate']), (5, 1, 20.0))
        self.assertEqual((c['cancelled_tickets'], c['cancelled_amount']), (5, Decimal('1000.00')))
        # refunds and unpaid attempts are dated by when they were created (now), so look at today
        today = timezone.localdate()
        now_stats = reports.cancellations(rng(today, today))
        refunds = {r['status']: (r['count'], r['amount']) for r in now_stats['refunds']}
        self.assertEqual(refunds['Processed'], (1, Decimal('1000.00')))
        self.assertEqual(refunds['Pending'], (1, Decimal('50.00')))
        self.assertEqual(now_stats['refund_total'], Decimal('1050.00'))
        self.assertEqual({r['status']: r['count'] for r in now_stats['unpaid']}['Pending payment'], 1)
        self.assertEqual({r['status']: r['count'] for r in c['unpaid']}['Pending payment'], 0)

    def test_user_growth_has_running_total(self):
        User.objects.all().update(date_joined=ist(2026, 1, 1))
        for i, day in enumerate((9, 9, 11)):
            u = make_user(f'new{i}')
            User.objects.filter(pk=u.pk).update(date_joined=ist(2026, 11, day, 14))
        growth = reports.user_growth(self.range)
        self.assertEqual([(g['period'].day, g['new'], g['total']) for g in growth], [(9, 2, 4), (10, 0, 4), (11, 1, 5), (12, 0, 5)])
        self.assertEqual(reports.headline(self.range)['new_users'], 3)

    def test_dashboard_query_count_is_constant(self):
        with CaptureQueriesContext(connection) as small:
            reports.build_dashboard(self.range, now=ist(2026, 11, 20))
        for i in range(30):
            self.book(self.u1, self.s1, 1, ist(2026, 11, 9, 8))
            make_movie(f'Extra {i}')
        with CaptureQueriesContext(connection) as large:
            reports.build_dashboard(self.range, now=ist(2026, 11, 20))
        self.assertEqual(len(small), len(large))
        self.assertLessEqual(len(large), 20)

    def test_aggregation_queries_never_load_booking_rows(self):
        # the work is done in SQL: every booking query is a GROUP BY / aggregate
        with CaptureQueriesContext(connection) as ctx:
            reports.build_dashboard(self.range, now=ist(2026, 11, 20))
        for q in ctx.captured_queries:
            if 'FROM "movies_booking"' in q['sql']:
                self.assertTrue(any(k in q['sql'] for k in ('SUM(', 'COUNT(')), q['sql'][:120])


class AccessTests(TestCase):
    def setUp(self):
        self.url = reverse('dashboard:home')

    def test_anonymous_is_sent_to_admin_login(self):
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 302)
        self.assertTrue(resp['Location'].startswith(reverse('admin:login')))

    def test_regular_user_and_plain_staff_are_forbidden(self):
        self.client.force_login(make_user('cust'))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.client.force_login(make_user('staff', is_staff=True))
        self.assertEqual(self.client.get(self.url).status_code, 403)
        self.assertEqual(self.client.get(reverse('dashboard:export', args=['revenue'])).status_code, 403)

    def test_non_staff_with_permission_is_still_forbidden(self):
        user = make_user('sneaky')
        user.user_permissions.add(Permission.objects.get(codename='view_dashboard'))
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code, 403)

    def test_staff_with_view_permission_sees_dashboard_but_cannot_export(self):
        user = make_user('analyst', is_staff=True)
        user.user_permissions.add(Permission.objects.get(codename='view_dashboard'))
        self.client.force_login(user)
        resp = self.client.get(self.url)
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'Export to CSV')
        self.assertEqual(self.client.get(reverse('dashboard:export', args=['revenue'])).status_code, 403)

    def test_group_permissions_work(self):
        group = Group.objects.create(name='Analysts')
        group.permissions.add(*Permission.objects.filter(codename__in=['view_dashboard', 'export_reports']))
        user = make_user('grp', is_staff=True)
        user.groups.add(group)
        self.client.force_login(user)
        self.assertEqual(self.client.get(self.url).status_code, 200)
        self.assertEqual(self.client.get(reverse('dashboard:export', args=['revenue'])).status_code, 200)

    def test_inactive_superuser_is_refused(self):
        user = make_user('gone', is_staff=True, is_superuser=True)
        self.client.force_login(user)
        User.objects.filter(pk=user.pk).update(is_active=False)
        self.assertNotEqual(self.client.get(self.url).status_code, 200)

    def test_nav_link_only_for_permitted_staff(self):
        self.client.force_login(make_user('cust'))
        self.assertNotContains(self.client.get('/'), 'Dashboard')
        self.client.force_login(make_user('boss', is_staff=True, is_superuser=True))
        self.assertContains(self.client.get('/'), reverse('dashboard:home'))


class PageTests(ReportData):
    def setUp(self):
        self.client.force_login(make_user('boss', is_staff=True, is_superuser=True))
        show = self.show(self.m1, self.a_screen, timezone.now() - timedelta(days=2), price=150)
        self.book(self.u1, show, 3, timezone.now() - timedelta(days=3))

    def test_page_renders_with_data_and_all_sections(self):
        resp = self.client.get(reverse('dashboard:home'))
        self.assertEqual(resp.status_code, 200)
        for text in ('Revenue today', 'Booking trends', 'Most booked movies', 'Top theaters', 'Occupancy per theater',
                     'Peak hours', 'Cancellations &amp; refunds', 'User growth', 'Export to CSV', 'Alpha', 'PVR'):
            self.assertContains(resp, text)
        self.assertContains(resp, '&#8377;450')

    def test_empty_database_range_renders(self):
        resp = self.client.get(reverse('dashboard:home') + '?start=2020-01-01&end=2020-01-31')
        self.assertEqual(resp.status_code, 200)
        self.assertContains(resp, 'No confirmed bookings in this date range')

    def test_custom_range_and_grouping_are_applied(self):
        url = reverse('dashboard:home') + '?start=2026-01-01&end=2026-12-31&group=month'
        resp = self.client.get(url)
        self.assertEqual(resp.context['rng'].group, 'month')
        self.assertEqual(len(resp.context['data']['trend']), 12)

    def test_invalid_dates_show_warning(self):
        self.assertContains(self.client.get(reverse('dashboard:home') + '?start=oops&end=2026-01-01'), 'YYYY-MM-DD')

    def test_names_cannot_break_out_of_the_chart_script(self):
        evil = make_movie('</script><script>alert(1)</script>')
        show = self.show(evil, self.b_screen, timezone.now() - timedelta(days=1))
        self.book(self.u1, show, 1, timezone.now() - timedelta(days=1))
        html = self.client.get(reverse('dashboard:home')).content.decode()
        block = html.split('id="chart-data" type="application/json">')[1].split('</script>')[0]
        self.assertNotIn('<script', block)
        self.assertIn('\\u003cscript', block)

    def test_page_query_count_is_bounded(self):
        with CaptureQueriesContext(connection) as ctx:
            self.client.get(reverse('dashboard:home'))
        self.assertLessEqual(len(ctx), 30)


class ExportTests(ReportData):
    def setUp(self):
        self.client.force_login(make_user('boss', is_staff=True, is_superuser=True))
        s = self.show(self.m1, self.a_screen, timezone.now() - timedelta(days=1), price=100)
        for i in range(5):
            self.book(self.u1 if i % 2 else self.u2, s, 1 + i % 2, timezone.now() - timedelta(days=2, hours=i))

    def rows(self, report, query=''):
        resp = self.client.get(reverse('dashboard:export', args=[report]) + query)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp['Content-Type'].startswith('text/csv'))
        self.assertIn('attachment; filename="bookmyseat-', resp['Content-Disposition'])
        text = b''.join(resp.streaming_content).decode('utf-8-sig')
        return list(csv.reader(io.StringIO(text)))

    def test_every_export_works(self):
        for key in ('revenue', 'movies', 'theaters', 'peak-hours', 'cancellations', 'users', 'bookings'):
            rows = self.rows(key)
            self.assertGreaterEqual(len(rows), 2, key)

    def test_revenue_export_matches_dashboard(self):
        rows = self.rows('revenue', '?range=7d')
        self.assertEqual(rows[0], ['Period', 'Revenue (INR)', 'Bookings', 'Tickets'])
        self.assertEqual(sum(Decimal(r[1]) for r in rows[1:]), reports.headline(parse_range({'range': '7d'}))['revenue'])
        self.assertEqual(len(rows) - 1, 7)

    def test_bookings_export_respects_range_and_lists_every_row(self):
        rows = self.rows('bookings', '?range=7d')
        self.assertEqual(len(rows) - 1, 5)
        self.assertEqual(rows[0][0], 'Booking ID')
        self.assertEqual(self.rows('bookings', '?start=2020-01-01&end=2020-01-02')[1:], [])
        self.assertEqual(rows[1][3], 'Alpha')

    def test_bookings_export_is_streamed_with_constant_queries(self):
        for i in range(40):
            self.book(self.u1, Show.objects.first(), 1, timezone.now() - timedelta(days=1, minutes=i))
        with CaptureQueriesContext(connection) as ctx:
            rows = self.rows('bookings', '?range=7d')
        self.assertEqual(len(rows) - 1, 45)
        self.assertLessEqual(len(ctx), 8)                                   # session/user + one streamed query

    def test_formula_injection_is_neutralised(self):
        for bad in ('=cmd|calc', '+1', '-2', '@SUM(A1)'):
            self.assertEqual(safe(bad), "'" + bad)
        self.assertEqual(safe('Normal'), 'Normal')
        self.assertEqual(safe(5), 5)
        make_movie('=HYPERLINK("http://x")')
        evil = Show.objects.create(movie=make_movie('=2+2'), screen=self.b_screen, start_time=timezone.now() - timedelta(days=1))
        self.book(self.u1, evil, 1, timezone.now() - timedelta(days=1))
        names = [r[0] for r in self.rows('movies', '?range=7d')[1:]]
        self.assertIn("'=2+2", names)

    def test_unknown_report_404(self):
        self.assertEqual(self.client.get(reverse('dashboard:export', args=['passwords'])).status_code, 404)

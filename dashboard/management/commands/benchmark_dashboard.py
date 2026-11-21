"""Measure the dashboard reports with and without the database indexes added for them.

    python manage.py benchmark_dashboard                  # prints a markdown report
    python manage.py benchmark_dashboard --runs 7 --output docs/benchmark_results.md

How it works (PostgreSQL only): the report functions are timed with the indexes in place, then - inside ONE
transaction that is always rolled back - the covering index and finally every dashboard index are dropped and the
same reports are timed again. DROP INDEX is transactional in PostgreSQL, so nothing is changed permanently. The table
is locked while this runs, so use a development / demo database, not one that is serving traffic.
"""
import statistics
import time
from datetime import date

from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.utils import timezone

from dashboard import reports
from dashboard.ranges import parse_range
from movies.models import Booking, Show

COVERING = ['booking_paid_cover_idx', 'booking_booked_at_idx']
OTHER_DASHBOARD_INDEXES = ['booking_status_conf_idx', 'booking_cancelled_idx', 'booking_show_status_idx',
                           'booking_status_exp_idx', 'show_start_idx', 'refund_status_created_idx',
                           'auth_user_date_joined_idx']
STATES = [('A. No dashboard indexes', 'only primary keys, unique and foreign-key indexes'),
          ('B. Simple indexes', 'status+confirmed_at, show+status, start_time, ... (no covering index)'),
          ('C. Final (covering index)', 'B plus the partial covering index booking_paid_cover_idx')]


class _Rollback(Exception):
    pass


class Command(BaseCommand):
    help = 'Benchmark the dashboard queries with and without indexes (PostgreSQL only).'

    def add_arguments(self, parser):
        parser.add_argument('--runs', type=int, default=5, help='Timed runs per query (median is reported)')
        parser.add_argument('--output', help='Also write the markdown report to this file')

    def handle(self, *args, **opts):
        if connection.vendor != 'postgresql':
            raise CommandError('The benchmark needs PostgreSQL (EXPLAIN ANALYZE and transactional DROP INDEX).')
        self.runs = opts['runs']
        today = timezone.localdate()
        ranges = {'today': parse_range({'range': 'today'}, today), 'last 7 days': parse_range({'range': '7d'}, today),
                  'last 30 days': parse_range({'range': '30d'}, today), 'last 12 months': parse_range({'range': '365d'}, today)}
        suites = self.suites()

        self.stdout.write('Dataset: ' + self.dataset_summary())
        results = {}          # state -> range -> suite -> ms
        plans = {}
        with connection.cursor() as cur:
            cur.execute('ANALYZE')

        results[STATES[2][0]], plans[STATES[2][0]] = self.measure(ranges, suites)
        try:
            with transaction.atomic():
                self.drop(COVERING)
                results[STATES[1][0]], plans[STATES[1][0]] = self.measure(ranges, suites)
                self.drop(OTHER_DASHBOARD_INDEXES)
                results[STATES[0][0]], plans[STATES[0][0]] = self.measure(ranges, suites)
                raise _Rollback
        except _Rollback:
            pass                                                              # every index is back
        with connection.cursor() as cur:
            cur.execute("SELECT count(*) FROM pg_indexes WHERE indexname = ANY(%s)", [COVERING + OTHER_DASHBOARD_INDEXES])
            restored = cur.fetchone()[0]
        if restored != len(COVERING + OTHER_DASHBOARD_INDEXES):
            raise CommandError(f'Only {restored} indexes found after the benchmark - run `migrate` to recreate them.')

        approach = self.compare_approaches(ranges['last 30 days'])
        report = self.render(results, plans, ranges, approach)
        self.stdout.write(report)
        if opts['output']:
            with open(opts['output'], 'w', encoding='utf-8') as fh:
                fh.write(report)
            self.stdout.write(self.style.SUCCESS(f'Written to {opts["output"]}'))

    # ---------------------------------------------------------------------------------------------
    def suites(self):
        return [
            ('Headline numbers', reports.headline),
            ('Revenue trend (grouped)', reports.trend),
            ('Peak hours', reports.peak_hours),
            ('Most booked movies', reports.top_movies),
            ('Theater revenue + occupancy', reports.theater_performance),
            ('Cancellations & refunds', reports.cancellations),
            ('User growth', reports.user_growth),
            ('Whole dashboard page', reports.build_dashboard),
        ]

    def dataset_summary(self):
        return (f'{Booking.objects.count():,} bookings, {Booking.objects.filter(status="confirmed").count():,} confirmed, '
                f'{Show.objects.count():,} shows')

    def drop(self, names):
        with connection.cursor() as cur:
            for name in names:
                cur.execute(f'DROP INDEX IF EXISTS "{name}"')

    def time_it(self, fn, rng):
        fn(rng)                                                               # warm-up (plan + cache)
        samples = []
        for _ in range(self.runs):
            start = time.perf_counter()
            fn(rng)
            samples.append((time.perf_counter() - start) * 1000)
        return statistics.median(samples)

    def measure(self, ranges, suites):
        out, plans = {}, {}
        for label, rng in ranges.items():
            out[label] = {name: self.time_it(fn, rng) for name, fn in suites}
            plan = reports.trend_queryset(rng).explain(analyze=True, buffers=True)
            plans[label] = plan
        return out, plans

    # ---------------------------------------------------------------------------------------------
    def compare_approaches(self, rng):
        """The same three numbers (revenue per day, tickets per movie, revenue per theater) done two ways."""
        from collections import defaultdict
        from django.db.models.functions import TruncDay  # noqa: F401  (documented below)

        def python_loop():
            per_day, per_movie, per_theater = defaultdict(int), defaultdict(int), defaultdict(int)
            qs = reports.sold(rng).select_related('show__movie', 'show__screen__theater')
            for b in qs:
                per_day[timezone.localtime(b.confirmed_at).date()] += b.total_amount
                per_movie[b.show.movie.name] += b.seat_count
                per_theater[b.show.screen.theater.name] += b.total_amount
            return per_day

        def n_plus_one(limit=2000):
            per_day, per_movie, per_theater = defaultdict(int), defaultdict(int), defaultdict(int)
            for b in reports.sold(rng)[:limit]:                              # no select_related: 3 extra queries per row
                per_day[timezone.localtime(b.confirmed_at).date()] += b.total_amount
                per_movie[b.show.movie.name] += b.seat_count
                per_theater[b.show.screen.theater.name] += b.total_amount
            return per_day

        def sql():
            reports.trend(rng)
            reports.top_movies(rng, limit=1000)
            reports.theater_performance(rng, limit=1000)

        n = reports.sold(rng).count()
        out = {'rows': n}
        for name, fn in (('sql', sql), ('python_loop', python_loop), ('n_plus_one_2000', n_plus_one)):
            start = time.perf_counter()
            fn()
            out[name] = (time.perf_counter() - start) * 1000
        out['n_plus_one_estimate'] = out['n_plus_one_2000'] * n / 2000
        return out

    def render(self, results, plans, ranges, approach):
        names = [s[0] for s in STATES]
        lines = [f'# Dashboard benchmark', '', f'Generated {date.today().isoformat()} on PostgreSQL. Dataset: {self.dataset_summary()}.',
                 f'Median of {self.runs} runs, milliseconds, after one warm-up run. Lower is better.', '']
        for label in ranges:
            lines += [f'## Range: {label}', '', '| Report | ' + ' | '.join(names) + ' | Speed-up A to C |',
                      '|---|' + '---:|' * (len(names) + 1)]
            for suite, _ in self.suites():
                vals = [results[n][label][suite] for n in names]
                lines.append(f'| {suite} | ' + ' | '.join(f'{v:,.1f}' for v in vals) + f' | {vals[0] / vals[2]:.1f}x |')
            lines.append('')
        lines += ['## State definitions', ''] + [f'* **{n}** - {d}' for n, d in STATES] + ['']
        a = approach
        lines += ['## Aggregating in SQL vs in Python (last 30 days, ' + f'{a["rows"]:,} confirmed bookings)', '',
                  'Revenue per day + tickets per movie + revenue per theater, computed three ways:', '',
                  '| Approach | Time (ms) |', '|---|---:|',
                  f'| GROUP BY in the database (what the dashboard does) | {a["sql"]:,.0f} |',
                  f'| Python loop over all bookings with select_related | {a["python_loop"]:,.0f} |',
                  f'| Python loop, one query per related object (first 2,000 rows measured) | {a["n_plus_one_2000"]:,.0f} |',
                  f'| ... same loop extrapolated to all {a["rows"]:,} rows (estimate) | {a["n_plus_one_estimate"]:,.0f} |', '']
        lines += ['## EXPLAIN (ANALYZE) of the revenue-trend query, last 7 days', '']
        for n in names:
            plan = plans[n]['last 7 days']
            keep = [ln for ln in plan.splitlines() if any(k in ln for k in ('Scan', 'Aggregate', 'Execution Time', 'Planning Time', 'Heap Fetches'))]
            lines += [f'**{n}**', '', '```', *[ln.rstrip() for ln in keep[:8]], '```', '']
        return '\n'.join(lines)

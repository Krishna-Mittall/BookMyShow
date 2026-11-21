# Dashboard performance: indexing and query design

The admin dashboard (`/dashboard/`) has to stay fast with **100,000+ bookings**. This page explains what was done
and shows measured results. Everything here can be reproduced:

```bash
python manage.py seed_demo --reset --yes      # 124k bookings, 121k payments, 13k shows (about 30 seconds)
python manage.py benchmark_dashboard --output docs/benchmark_results.md
```

Test data: 124,332 bookings (112,915 confirmed, 6,617 cancelled after payment, 4,800 never paid), 13,089 shows,
23 screens in 16 theaters, 1,500 users, spread over the last 180 days. PostgreSQL 16, one small machine.
The raw benchmark output is in [`benchmark_results.md`](benchmark_results.md).

## 1. Query design (the biggest win)

Every number on the dashboard is produced by **one `GROUP BY` query in the database** (`Sum`, `Count`,
`TruncDay/Week/Month/Year`, `ExtractHour`). No report loads booking rows into Python.

| Report | How it is computed |
|---|---|
| Revenue / bookings / tickets per day, week, month, year | `WHERE confirmed_at in range` + `GROUP BY date_trunc(...)` - one query for all three measures |
| Revenue today / week / month / year tiles | one query with four filtered `SUM(... FILTER (WHERE ...))` |
| Peak hours | `GROUP BY EXTRACT(hour ...)`, two queries (hour paid, hour of the show) |
| Most booked movies | `GROUP BY show.movie_id` (ids only), names fetched afterwards for the top 10 only |
| Top theaters / occupancy | two small grouped queries (seats offered per theater, tickets sold per theater) merged in Python - they are never joined, so rows are not multiplied |
| Cancellation / refund stats | one conditional aggregate (`COUNT(...) FILTER`) + one `GROUP BY status` on refunds + one on unpaid bookings |
| User growth | `GROUP BY date_trunc` on `date_joined` + one `COUNT` for the starting total |

The whole page is **about 17 queries, and the count does not change as data grows** (asserted in
`dashboard/tests`: adding bookings and movies leaves the number of queries unchanged).

Measured on the 30-day range (27,557 confirmed bookings), same three results (revenue per day, tickets per movie,
revenue per theater):

| Approach | Time |
|---|---:|
| `GROUP BY` in the database (what the dashboard does) | **56 ms** |
| Python loop over all bookings with `select_related` | 1,372 ms |
| Python loop with one query per related object (the classic N+1) | ~51,000 ms (estimated from 2,000 measured rows: 3,725 ms) |

Other design choices:

* Dates are whole local days (IST) turned into a half-open range `start <= x < end`, so a plain index range scan can be used.
* Gaps in the chart (days without sales) are filled in Python from the small result set, not with a SQL calendar join.
* CSV exports stream with `.values_list(...).iterator(chunk_size=2000)`, so the 100,000-row bookings export never holds
  more than one chunk in memory and does not create model instances.
* `Count('*')` is used instead of `Count('id')` so the database can answer from an index without touching the table.

## 2. Indexes

| Index | Table / columns | Used for |
|---|---|---|
| `booking_paid_cover_idx` | `movies_booking (confirmed_at) INCLUDE (status, total_amount, seat_count, show_id) WHERE confirmed_at IS NOT NULL` | **Every revenue, trend, ranking, peak-hour and cancellation report.** Partial: unpaid bookings are not in it, so it is smaller. Covering: the `INCLUDE` columns are everything the aggregates read, so PostgreSQL can do an *index-only scan* and never visit the table (`Heap Fetches: 0`). |
| `booking_status_conf_idx` | `(status, confirmed_at)` | Cancellations queries that filter on status first; also the fallback when the covering index is absent. |
| `booking_booked_at_idx` | `(booked_at)` | "Bookings that were never paid" funnel (filtered by when they were started). |
| `booking_cancelled_idx` | `(cancelled_at)` | Cancellation reports by cancellation date. |
| `booking_show_status_idx` | `(show_id, status)` | Occupancy per theater (sold seats of a show), seat map, "is this show full". |
| `show_start_idx` | `movies_show (start_time)` | Occupancy: shows that started in the range. |
| `refund_status_created_idx` | `payments_refund (status, created_at)` | Refund statistics. |
| `auth_user_date_joined_idx` | `auth_user (date_joined)` | User-growth report (Django's user table has no such index). |

Indexes that existed already for other features (`booking_user_created_idx` for booking history, `seat_show_status_idx`
for the seat map, `payment_status_paid_idx`) are not repeated here.

**Write cost.** Each index slows inserts a little. A booking is written once and updated twice (hold, confirm), and the
dashboard indexes are small (the covering index is about 9 MB for 113,000 paid bookings), so this is a good trade for a
reporting-heavy admin screen.

## 3. Measured effect of the indexes

`benchmark_dashboard` times each report function three times - **A** with only primary/unique/foreign-key indexes,
**B** with the simple indexes, **C** with the final covering index - and rolls everything back afterwards
(`DROP INDEX` is transactional in PostgreSQL). Median of 7 runs, milliseconds, whole dashboard page:

| Date range | A. no indexes | B. simple | C. final | A to C |
|---|---:|---:|---:|---:|
| today | 113.7 | 49.8 | 39.8 | **2.9x** |
| last 7 days | 139.5 | 77.2 | 80.1 | **1.7x** |
| last 30 days | 179.5 | 166.4 | 142.0 | **1.3x** |
| last 12 months (= whole table) | 324.6 | 342.8 | 309.6 | 1.0x |

Individual reports benefit more (for "today": headline numbers 11.3 to 2.6 ms, revenue trend 10.7 to 1.4 ms, peak hours
33.4 to 5.2 ms, cancellations 29.4 to 4.7 ms; for "last 7 days": headline numbers 19.1 to 2.8 ms). The "whole page" number is
diluted by queries that no index can help, mainly the occupancy computation and the peak-hour `EXTRACT`.

How the plan changes for "last 7 days" (7,469 matching rows):

```
A  Seq Scan on movies_booking                                     12.9 ms
B  Bitmap Index Scan on booking_status_conf_idx + Heap Scan        4.6 ms
C  Index Only Scan using booking_paid_cover_idx  (Heap Fetches: 0)  4.4 ms
```

### Honest reading of the numbers

* **Narrow ranges (today, a week, a month) are what an admin looks at most, and that is where the indexes pay off**: the
  database reads only the rows of the range instead of the whole table, and the gap widens as the table grows (the
  sequential scan grows with *all* bookings, the index scan with the bookings *in the range*).
* **A range that covers most of the table gets no help from any index** - PostgreSQL correctly prefers a sequential scan
  there. With 113,000 rows it still takes only 60-100 ms per report because the work is done inside the database.
* The covering index (C) over the simple one (B) is a modest extra gain at this size (about 1.1x to 2.6x, best for the cancellation,
  headline and trend reports). Its main benefit is that cost depends on the index size, not on the row width, which matters more as
  the table grows. It requires the table to be vacuumed regularly (PostgreSQL's autovacuum does this); `seed_demo` runs
  `VACUUM ANALYZE` after loading.
* At the target size the unindexed page is already usable (0.3 s). The point of the work is that it **stays** usable: the
  query count is fixed, the work is in the database, and the common narrow ranges use indexes.

## 4. Other things that keep the dashboard fast

* No per-row Python and no template-time queries: the page receives plain lists and dicts.
* Charts are drawn in the browser from a small JSON block (at most a few hundred points).
* The one expensive-looking item, the detailed bookings CSV, is streamed.
* The booking/seat flow (holds, payments) does not read the dashboard indexes at all, so analytics cannot slow
  customers down; reports are read-only `SELECT`s.

## 5. If the data grows 10x or more

* Add a materialised daily summary table (one row per day / theater / movie) refreshed by a Celery beat task and let the
  yearly/monthly charts read from it. The reports module is the only place that would change.
* Partition `movies_booking` by month on `confirmed_at`.
* Run the reports on a read replica.

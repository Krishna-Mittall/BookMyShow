# Dashboard benchmark

Generated 2026-11-21 on PostgreSQL. Dataset: 124,332 bookings, 112,915 confirmed, 13,089 shows.
Median of 7 runs, milliseconds, after one warm-up run. Lower is better.

## Range: today

| Report | A. No dashboard indexes | B. Simple indexes | C. Final (covering index) | Speed-up A to C |
|---|---:|---:|---:|---:|
| Headline numbers | 11.3 | 2.0 | 2.6 | 4.3x |
| Revenue trend (grouped) | 10.7 | 1.6 | 1.4 | 7.8x |
| Peak hours | 33.4 | 4.9 | 5.2 | 6.4x |
| Most booked movies | 12.9 | 3.5 | 4.1 | 3.2x |
| Theater revenue + occupancy | 16.5 | 6.7 | 7.6 | 2.2x |
| Cancellations & refunds | 29.4 | 12.4 | 4.7 | 6.3x |
| User growth | 1.9 | 1.8 | 2.1 | 0.9x |
| Whole dashboard page | 113.7 | 49.8 | 39.8 | 2.9x |

## Range: last 7 days

| Report | A. No dashboard indexes | B. Simple indexes | C. Final (covering index) | Speed-up A to C |
|---|---:|---:|---:|---:|
| Headline numbers | 19.1 | 3.9 | 2.8 | 6.8x |
| Revenue trend (grouped) | 11.9 | 4.4 | 4.9 | 2.4x |
| Peak hours | 25.3 | 9.9 | 11.3 | 2.2x |
| Most booked movies | 14.5 | 5.1 | 5.8 | 2.5x |
| Theater revenue + occupancy | 21.2 | 13.0 | 11.7 | 1.8x |
| Cancellations & refunds | 22.7 | 14.6 | 7.2 | 3.1x |
| User growth | 1.8 | 1.7 | 1.7 | 1.1x |
| Whole dashboard page | 139.5 | 77.2 | 80.1 | 1.7x |

## Range: last 30 days

| Report | A. No dashboard indexes | B. Simple indexes | C. Final (covering index) | Speed-up A to C |
|---|---:|---:|---:|---:|
| Headline numbers | 14.0 | 8.7 | 5.4 | 2.6x |
| Revenue trend (grouped) | 25.0 | 29.4 | 13.8 | 1.8x |
| Peak hours | 46.4 | 33.4 | 26.3 | 1.8x |
| Most booked movies | 16.6 | 20.4 | 11.7 | 1.4x |
| Theater revenue + occupancy | 38.9 | 38.9 | 35.8 | 1.1x |
| Cancellations & refunds | 26.7 | 29.4 | 16.9 | 1.6x |
| User growth | 2.9 | 2.9 | 2.6 | 1.1x |
| Whole dashboard page | 179.5 | 166.4 | 142.0 | 1.3x |

## Range: last 12 months

| Report | A. No dashboard indexes | B. Simple indexes | C. Final (covering index) | Speed-up A to C |
|---|---:|---:|---:|---:|
| Headline numbers | 15.7 | 17.5 | 16.8 | 0.9x |
| Revenue trend (grouped) | 62.3 | 63.2 | 64.7 | 1.0x |
| Peak hours | 92.1 | 93.1 | 114.6 | 0.8x |
| Most booked movies | 25.9 | 28.0 | 24.1 | 1.1x |
| Theater revenue + occupancy | 60.7 | 59.1 | 62.6 | 1.0x |
| Cancellations & refunds | 29.2 | 31.0 | 30.9 | 0.9x |
| User growth | 2.2 | 2.4 | 2.4 | 0.9x |
| Whole dashboard page | 324.6 | 342.8 | 309.6 | 1.0x |

## State definitions

* **A. No dashboard indexes** - only primary keys, unique and foreign-key indexes
* **B. Simple indexes** - status+confirmed_at, show+status, start_time, ... (no covering index)
* **C. Final (covering index)** - B plus the partial covering index booking_paid_cover_idx

## Aggregating in SQL vs in Python (last 30 days, 27,557 confirmed bookings)

Revenue per day + tickets per movie + revenue per theater, computed three ways:

| Approach | Time (ms) |
|---|---:|
| GROUP BY in the database (what the dashboard does) | 56 |
| Python loop over all bookings with select_related | 1,372 |
| Python loop, one query per related object (first 2,000 rows measured) | 3,725 |
| ... same loop extrapolated to all 27,557 rows (estimate) | 51,328 |

## EXPLAIN (ANALYZE) of the revenue-trend query, last 7 days

**A. No dashboard indexes**

```
GroupAggregate  (cost=5050.55..5263.72 rows=7100 width=56) (actual time=11.876..12.852 rows=7 loops=1)
        ->  Seq Scan on movies_booking  (cost=0.00..4595.38 rows=7114 width=15) (actual time=8.350..10.947 rows=7469 loops=1)
Planning Time: 0.100 ms
Execution Time: 12.870 ms
```

**B. Simple indexes**

```
GroupAggregate  (cost=3270.36..3483.53 rows=7100 width=56) (actual time=3.534..4.534 rows=7 loops=1)
        ->  Bitmap Heap Scan on movies_booking  (cost=271.12..2815.19 rows=7114 width=15) (actual time=0.464..2.616 rows=7469 loops=1)
              ->  Bitmap Index Scan on booking_status_conf_idx  (cost=0.00..269.34 rows=7114 width=0) (actual time=0.443..0.444 rows=7469 loops=1)
Planning Time: 0.123 ms
Execution Time: 4.558 ms
```

**C. Final (covering index)**

```
GroupAggregate  (cost=959.60..1172.78 rows=7100 width=56) (actual time=3.385..4.383 rows=7 loops=1)
        ->  Index Only Scan using booking_paid_cover_idx on movies_booking  (cost=0.42..504.43 rows=7114 width=15) (actual time=0.018..2.474 rows=7469 loops=1)
              Heap Fetches: 0
Planning Time: 0.126 ms
Execution Time: 4.403 ms
```

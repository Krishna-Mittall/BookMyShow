# BookMySeat - real-time movie ticket booking (Django)

A BookMyShow-style website built on the training project *djnago-bookmyshow-clone* (Django + Bootstrap, server-rendered
templates). The six internship tasks were added as features on top of that code base.

| # | Task | Where |
|---|---|---|
| 1 | Movie discovery: search, filters (genre, language, city, theater, release date, rating, show timing), sorting, live count, pagination, "Recommended for You" | `movies/discovery.py`, `movies/views.py`, `templates/movies/movie_list.html` |
| 2 | PDF ticket with QR code, e-mailed through Celery (auto-retry), downloadable from booking history | `movies/tickets.py`, `movies/tasks.py`, `movies/ticket_views.py` |
| 3 | Movie management in Django admin, trailer embed, posters, certification, reviews and ratings, similar/trending/recent | `movies/models.py`, `movies/admin.py`, `movies/signals.py`, `templates/movies/movie_detail.html` |
| 4 | Razorpay payments: success / failed / cancelled / retry, verified webhook, refunds, transaction records, no duplicate bookings | `payments/` |
| 5 | Smart seat reservation: live availability, 2-minute hold with auto-release, concurrency safe | `movies/seat_service.py`, `templates/movies/seat_selection.html` |
| 6 | Admin analytics dashboard: revenue, trends, occupancy, top movies/theaters, peak hours, cancellations, user growth, date range, CSV export, indexing | `dashboard/`, `docs/PERFORMANCE.md` |

## Architecture

```
Browser ──► Vercel (Django, WSGI) ──► PostgreSQL (Neon)
                  │  publish task            ▲
                  ▼                          │
             Redis (Upstash) ◄── Celery worker + beat (Render) ── e-mail via Brevo
Razorpay ── webhook ──► /payments/webhook/razorpay/
Posters ── Cloudinary
```

* The web app never waits for e-mail: confirming a booking only publishes a Celery task (broker timeout 2 s, errors are
  swallowed and the periodic sweep re-sends). The PDF is generated on demand for downloads, so it works even if the
  worker is asleep.
* Seats are held with `transaction.atomic()` + `select_for_update()` (rows locked in primary-key order); a hold expires
  after 120 s and is released lazily on every read plus by a Celery beat sweep.
* A booking is confirmed only after the Razorpay signature (checkout) or the webhook (server side) is verified.
  `WebhookEvent` has a unique event id and the payment/booking/seat rows are locked, so duplicate deliveries and
  duplicate confirmations are no-ops. A payment that arrives after the hold expired is re-claimed if the seats are
  still free, otherwise refunded automatically.

## Run locally

```bash
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env              # set DATABASE_URL (PostgreSQL recommended) and Razorpay TEST keys
python manage.py migrate
python manage.py seed_demo        # optional: catalogue + ~120,000 bookings, prints demo logins
python manage.py runserver

# in a second terminal (needs Redis; set REDIS_URL) - ticket e-mails and seat-hold sweeps
celery -A bookmyseat worker -B -l info
```

Without `REDIS_URL` set to a running Redis, bookings still work; ticket e-mails stay `pending` until a worker runs.
For quick local trials set `CELERY_TASK_ALWAYS_EAGER=True` to run tasks inline. E-mails print to the console unless
`BREVO_API_KEY` (or SMTP settings) is set.

Tests: `python manage.py test` (150+ tests; PostgreSQL recommended, they include real multi-thread seat races).

## Deployment

### 1. Accounts (all free tiers)

| Service | Used for | What to copy |
|---|---|---|
| Neon (neon.tech) | PostgreSQL | pooled connection string -> `DATABASE_URL` (ends with `?sslmode=require`) |
| Upstash (upstash.com) | Redis for Celery | `rediss://...` URL -> `REDIS_URL` |
| Cloudinary | movie posters | `CLOUDINARY_URL` |
| Brevo (brevo.com) | ticket e-mails (HTTPS API) | API key -> `BREVO_API_KEY`; verify a sender -> `DEFAULT_FROM_EMAIL` |
| Razorpay | payments (TEST mode, no KYC) | `RAZORPAY_KEY_ID`, `RAZORPAY_KEY_SECRET` |
| Vercel | the website | - |
| Render | Celery worker | - |

### 2. Vercel (website)

1. Push this repository to GitHub, then *Add New > Project* in Vercel and import it. Vercel detects Django through
   `manage.py` and `WSGI_APPLICATION`, runs `collectstatic` itself and serves static files from its CDN
   (`vercel.json` only sets the function timeout and excludes `media/`, `docs/` and tests from the bundle;
   `.python-version` selects Python 3.13).
2. Environment variables (Project > Settings > Environment Variables):

   | Variable | Value |
   |---|---|
   | `SECRET_KEY` | long random string |
   | `DATABASE_URL` | Neon string |
   | `REDIS_URL` | Upstash `rediss://` URL |
   | `SITE_URL` | `https://<your-project>.vercel.app` (used for the ticket QR verification link) |
   | `CSRF_TRUSTED_ORIGINS` | `https://<your-project>.vercel.app` (and your custom domain, comma separated) |
   | `ALLOWED_HOSTS` | `.vercel.app` (add custom domains, comma separated) |
   | `RAZORPAY_KEY_ID` / `RAZORPAY_KEY_SECRET` / `RAZORPAY_WEBHOOK_SECRET` | from Razorpay |
   | `CLOUDINARY_URL` | from Cloudinary |
   | `BREVO_API_KEY` / `DEFAULT_FROM_EMAIL` | from Brevo |

   `DEBUG` is automatically off on Vercel (it sets `VERCEL=1`).
3. Create the schema and demo data once, from your computer, against the Neon database:

   ```bash
   export DATABASE_URL='postgresql://...neon.tech/...?sslmode=require'
   export CLOUDINARY_URL='cloudinary://...'
   python manage.py migrate
   python manage.py seed_demo --admin-password '<choose one>' --demo-password '<choose one>'
   ```
   (`--bookings 20000` makes it smaller if you want less than ~250 MB of data on Neon's free plan.)
4. Deploy. Open `/admin/` and `/dashboard/` and log in with the admin account.

### 3. Razorpay webhook

Dashboard > Settings > Webhooks > Add: URL `https://<your-project>.vercel.app/payments/webhook/razorpay/`,
a secret of your choice (= `RAZORPAY_WEBHOOK_SECRET`), events `payment.captured`, `order.paid`, `payment.failed`,
`refund.processed`, `refund.failed`. In test mode pay with card `4111 1111 1111 1111`, any future expiry, any CVV,
OTP `1234`/Success on the test bank page (UPI test: `success@razorpay`).

### 4. Render (Celery worker + beat)

*New > Blueprint* from this repo (uses `render.yaml`), or *New > Web Service* with build `pip install -r requirements.txt`
and start `python render_worker.py`. Fill the same `DATABASE_URL`, `REDIS_URL`, `SECRET_KEY`, `SITE_URL`, Razorpay,
Brevo and Cloudinary variables. Free web services sleep after 15 minutes without HTTP traffic, so create a free monitor
(UptimeRobot / cron-job.org) that requests `https://<worker>.onrender.com/healthz` every 5 minutes. Nothing is lost while
it sleeps: tasks wait in Redis and the sweep re-sends pending ticket e-mails once it is awake.

## Roles and permissions

| Account | Rights |
|---|---|
| Superuser (`admin`) | Django admin (movies, genres, languages, cast, theaters, screens, shows, bookings, reviews, payments) + dashboard + CSV export |
| Staff in group *Dashboard Analysts* (`analyst`) | dashboard (`dashboard.view_dashboard`) and CSV export (`dashboard.export_reports`) only |
| Normal user | booking, profile, reviews |

## Performance

See [`docs/PERFORMANCE.md`](docs/PERFORMANCE.md) (query design, indexes, measured before/after with 124,332 bookings).
`python manage.py benchmark_dashboard` reproduces the numbers.

## Management commands

| Command | Purpose |
|---|---|
| `extend_shows [--days 21]` | repeats each screen's weekly timetable so there are always bookable shows (demo data) |
| `seed_demo [--bookings N] [--reset --yes]` | demo catalogue, users and bookings (also creates `admin`, `analyst`, `customer`) |
| `enrich_demo_movies` | fills every movie with a detailed description, a trailer and 2+ extra posters (no deletions; safe on a live DB) |
| `benchmark_dashboard` | times the dashboard with and without its indexes (PostgreSQL; rolls back) |

"""Load demo data: a realistic catalogue plus 100,000+ bookings spread over six months, so the dashboard,
the discovery filters and the performance claims can be demonstrated and measured.

    python manage.py seed_demo                    # ~120,000 bookings
    python manage.py seed_demo --bookings 20000   # smaller (e.g. for a database with little free space)
    python manage.py seed_demo --reset --yes      # wipe movies / bookings / payments first, then seed

Bookings are inserted in bulk (they do not go through the payment flow) but follow the same rules as real ones:
confirmed bookings own their seats, cancelled ones have a processed refund, unpaid ones never hold money.
"""
import bisect
import io
import math
import os
import random
import secrets
from collections import defaultdict
from contextlib import contextmanager
from datetime import datetime, time, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import Group, Permission, User
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from django.db import connection, transaction
from django.db.models import Avg, Count
from django.utils import timezone

from dashboard.demo_text import describe
from movies.models import (Booking, CastMember, City, Genre, Language, Movie, MoviePoster, RecentlyViewed, Review, Screen,
                           Seat, Show, Theater, row_label)
from payments.models import Payment, Refund


CITIES = [('Gwalior', 'Madhya Pradesh'), ('Delhi', 'Delhi'), ('Mumbai', 'Maharashtra'), ('Bengaluru', 'Karnataka'),
          ('Hyderabad', 'Telangana'), ('Pune', 'Maharashtra'), ('Jaipur', 'Rajasthan'), ('Kolkata', 'West Bengal')]
THEATER_NAMES = ['PVR Cinemas', 'INOX Megaplex', 'Cinepolis', 'Carnival Cinemas', 'Miraj Cinemas', 'Wave Cinemas']
GENRES = ['Action', 'Comedy', 'Drama', 'Thriller', 'Romance', 'Sci-Fi', 'Horror', 'Animation', 'Family']
LANGUAGES = ['Hindi', 'English', 'Tamil', 'Telugu', 'Marathi']
CERTS = ['U', 'UA', 'UA', 'A']
FIRST = ['Aarav', 'Vivaan', 'Aditya', 'Krish', 'Ishaan', 'Riya', 'Ananya', 'Diya', 'Kavya', 'Meera', 'Rohan', 'Saanvi',
         'Arjun', 'Neha', 'Pooja', 'Rahul', 'Sneha', 'Varun', 'Tanvi', 'Yash']
LAST = ['Sharma', 'Verma', 'Gupta', 'Singh', 'Patel', 'Iyer', 'Reddy', 'Nair', 'Joshi', 'Mehta', 'Khan', 'Das']
CAST = [('Aryan Kapoor', 'actor'), ('Meenal Rao', 'actor'), ('Dev Malhotra', 'actor'), ('Isha Bhatt', 'actor'),
        ('Kabir Sethi', 'actor'), ('Naina Joshi', 'actor'), ('Rajiv Menon', 'actor'), ('Tara Banerjee', 'actor'),
        ('Zoya Hussain', 'actor'), ('Vikram Chauhan', 'actor'), ('Anil Deshmukh', 'director'), ('Sunita Pillai', 'director'),
        ('Farhan Qureshi', 'director'), ('Leela Narayan', 'director')]
# Invented titles - no real films.
TITLES = ['Midnight Express Run', 'The Last Monsoon', 'Neon Horizon', 'Laddoo Ladies Club', 'Raja of the Ravines',
          'Chai & Chaos', 'Operation Sunrise', 'The Silent Lighthouse', 'Dil Ki Dukaan', 'Quantum Alley', 'Fortune Fridays',
          'Whisper Hills', 'Turbo Tiger', 'Moonlight Mechanic', 'Shaadi Season', 'Echoes of Jaisalmer', 'Iron Monk',
          'The Great Bangalore Heist', 'Little Lanterns', 'Cosmic Kabaddi']
# Public-domain / open-licence trailers (Blender Foundation) so the embed can be demonstrated.
DEMO_TRAILERS = ['https://www.youtube.com/watch?v=aqz-KE-bpKQ', 'https://youtu.be/YE7VzlLtp-4']
SLOTS = [time(10, 0), time(13, 30), time(17, 0), time(20, 30)]
SLOT_WEIGHT = [0.55, 0.8, 1.0, 1.35]
HOUR_WEIGHT = [1, 0.5, 0.3, 0.2, 0.2, 0.3, 0.6, 1, 1.5, 2, 2.5, 3, 3.5, 3, 2.5, 2.5, 3, 3.5, 4.5, 5.5, 6, 5.5, 4, 2]
SIZE_CHOICES, SIZE_WEIGHTS = [1, 2, 3, 4, 5, 6], [18, 40, 18, 16, 5, 3]
METHODS = ['upi', 'upi', 'upi', 'card', 'card', 'netbanking', 'wallet']


class Command(BaseCommand):
    help = 'Seed demo data (catalogue, users, and 100,000+ bookings) for the dashboard and performance demo.'

    def add_arguments(self, parser):
        parser.add_argument('--bookings', type=int, default=120_000, help='Total bookings to create (default 120000)')
        parser.add_argument('--days', type=int, default=180, help='Days of history (default 180)')
        parser.add_argument('--users', type=int, default=1500)
        parser.add_argument('--seed', type=int, default=2026, help='Random seed (same seed = same data)')
        parser.add_argument('--reset', action='store_true', help='Delete existing movies/bookings/payments first')
        parser.add_argument('--yes', action='store_true', help='Confirm --reset')
        parser.add_argument('--admin-password', default=os.environ.get('DEMO_ADMIN_PASSWORD', ''),
                           help='Password for the demo admin account (default: random, printed once)')
        parser.add_argument('--demo-password', default=os.environ.get('DEMO_USER_PASSWORD', ''),
                           help='Password for the demo customer / analyst accounts (default: random, printed once)')

    # ------------------------------------------------------------------------------------------------
    def handle(self, *args, **opts):
        self.rng = random.Random(opts['seed'])
        self.now = timezone.now()
        self.tz = timezone.get_current_timezone()
        if opts['reset']:
            if not opts['yes']:
                raise CommandError('--reset deletes all movies, shows, bookings and payments. Re-run with --yes to confirm.')
            self.reset()
        elif Booking.objects.count() > 1000 and Movie.objects.filter(name__in=TITLES).exists():
            self.stdout.write(self.style.WARNING('Demo data is already loaded (use --reset --yes to start over).'))
            return
        if opts['bookings'] < 50:
            raise CommandError('--bookings must be at least 50')

        admin_pw = opts['admin_password'] or secrets.token_urlsafe(12)
        demo_pw = opts['demo_password'] or secrets.token_urlsafe(12)

        self.stdout.write('Catalogue ...')
        genres, languages, cast = self.make_lookup_data()
        theaters, screens = self.make_theaters()
        movies = self.make_movies(genres, languages, cast)
        self.stdout.write(f'  {len(movies)} movies, {len(theaters)} theaters, {len(screens)} screens')

        self.stdout.write('Users ...')
        users, weights = self.make_users(opts['users'], opts['days'])
        accounts = self.make_accounts(admin_pw, demo_pw)

        self.stdout.write('Shows ...')
        shows = self.make_shows(screens, movies, opts['days'])
        self.stdout.write(f'  {len(shows):,} shows')

        self.stdout.write('Bookings, payments and refunds ...')
        stats = self.make_bookings(shows, users, weights, opts['bookings'], accounts['customer'])
        self.make_reviews(movies)
        self.make_recently_viewed(accounts['customer'], movies)

        if connection.vendor == 'postgresql':
            self.stdout.write('Analysing tables ...')
            with connection.cursor() as cur:
                cur.execute('VACUUM ANALYZE')           # refreshes planner statistics and the visibility map (index-only scans)

        self.stdout.write(self.style.SUCCESS(
            f'\nDone: {stats["bookings"]:,} bookings ({stats["confirmed"]:,} confirmed, {stats["cancelled"]:,} cancelled after '
            f'payment, {stats["unpaid"]:,} never paid), {stats["payments"]:,} payments, {stats["refunds"]:,} refunds.'))
        self.stdout.write('\nAccounts created')
        self.stdout.write(f'  admin     username: admin     password: {admin_pw}   (superuser - Django admin + dashboard + CSV export)')
        self.stdout.write(f'  analyst   username: analyst   password: {demo_pw}   (staff, dashboard view + CSV export only)')
        self.stdout.write(f'  customer  username: customer  password: {demo_pw}   (normal user with booking history)')

    # ------------------------------------------------------------------------------------------------
    def reset(self):
        self.stdout.write('Deleting existing data ...')
        tables = [m._meta.db_table for m in (Refund, Payment, Seat, Booking, Review, RecentlyViewed, Show, Screen, Theater,
                                              City, MoviePoster, Movie, CastMember)]
        with connection.cursor() as cur:
            if connection.vendor == 'postgresql':
                cur.execute('TRUNCATE ' + ', '.join(f'"{t}"' for t in tables) + ' RESTART IDENTITY CASCADE')
            else:
                for model in (Refund, Payment, Seat, Booking, Review, RecentlyViewed, Show, Screen, Theater, City, MoviePoster,
                              Movie, CastMember):
                    model.objects.all().delete()
        User.objects.filter(username__startswith='demo_').delete()

    @contextmanager
    def keep_timestamps(self, *models):
        """bulk_create would overwrite auto_now(_add) fields with 'now'; we need the historical values."""
        saved = []
        for model in models:
            for f in model._meta.fields:
                if getattr(f, 'auto_now_add', False) or getattr(f, 'auto_now', False):
                    saved.append((f, f.auto_now_add, f.auto_now))
                    f.auto_now_add = f.auto_now = False
        try:
            yield
        finally:
            for f, a, b in saved:
                f.auto_now_add, f.auto_now = a, b

    # ------------------------------------------------------------------------------------------------
    def make_lookup_data(self):
        genres = [Genre.objects.get_or_create(name=n)[0] for n in GENRES]
        languages = [Language.objects.get_or_create(name=n)[0] for n in LANGUAGES]
        cast = [CastMember.objects.get_or_create(name=n, role=r)[0] for n, r in CAST]
        return genres, languages, cast

    def make_theaters(self):
        theaters, screens = [], []
        for ci, (city_name, state) in enumerate(CITIES):
            city, _ = City.objects.get_or_create(name=city_name, defaults={'state': state})
            for ti in range(2):                                                   # two theaters per city
                name = f'{THEATER_NAMES[(ci + ti * 2) % len(THEATER_NAMES)]} {city_name}'
                theater, _ = Theater.objects.get_or_create(name=name, city=city, defaults={'address': f'{city_name} city centre'})
                theaters.append(theater)
                for si in range(self.rng.choice([1, 1, 2])):
                    fmt = 'IMAX' if (si == 0 and ti == 0 and ci < 4) else self.rng.choice(['2D', '2D', '3D'])
                    screen, _ = Screen.objects.get_or_create(
                        theater=theater, name=f'Screen {si + 1}',
                        defaults={'screen_format': fmt, 'rows': self.rng.randint(5, 8), 'seats_per_row': self.rng.choice([8, 10])})
                    screens.append(screen)
        return theaters, screens

    def poster(self, title, hue_seed, size=(400, 600)):
        from PIL import Image, ImageDraw, ImageFont
        r = random.Random(hue_seed)
        top = tuple(r.randint(20, 120) for _ in range(3))
        bottom = tuple(min(255, c + r.randint(60, 140)) for c in top)
        img = Image.new('RGB', size)
        draw = ImageDraw.Draw(img)
        for y in range(size[1]):
            t = y / size[1]
            draw.line([(0, y), (size[0], y)], fill=tuple(int(top[i] * (1 - t) + bottom[i] * t) for i in range(3)))
        for _ in range(6):                                                         # soft shapes
            x, y, rad = r.randint(0, size[0]), r.randint(0, size[1]), r.randint(40, 140)
            draw.ellipse([x - rad, y - rad, x + rad, y + rad], outline=(255, 255, 255), width=2)
        try:
            font = ImageFont.load_default(size=34)
        except TypeError:
            font = ImageFont.load_default()
        words, lines, line = title.split(), [], ''
        for w in words:
            if len(line + ' ' + w) > 14 and line:
                lines.append(line)
                line = w
            else:
                line = (line + ' ' + w).strip()
        lines.append(line)
        y = size[1] - 60 - 42 * len(lines)
        for ln in lines:
            draw.text((24, y), ln, fill=(255, 255, 255), font=font)
            y += 42
        buf = io.BytesIO()
        img.save(buf, 'JPEG', quality=82)
        return ContentFile(buf.getvalue())

    def make_movies(self, genres, languages, cast):
        movies = []
        today = timezone.localdate()
        for i, title in enumerate(TITLES):
            # release dates: most already released over the last year, a couple "coming soon" within the next week
            release = today + timedelta(days=self.rng.randint(1, 6)) if i >= len(TITLES) - 2 else \
                today - timedelta(days=self.rng.randint(5, 175))
            movie = Movie(name=title, language=self.rng.choice(languages[:2] * 2 + languages[2:]), release_date=release,
                          duration_minutes=self.rng.randint(95, 170), certification=self.rng.choice(CERTS),
                          description=f'{title}: a demo film created for BookMySeat. Book seats, pay securely and get your ticket by e-mail.',
                          trailer_url=DEMO_TRAILERS[i % 2] if i < 4 else '')
            movie.image.save(f'demo-{i}.jpg', self.poster(title, i), save=False)
            movie.save()
            movie.genres.set(self.rng.sample(genres, self.rng.choice([1, 2, 2, 3])))
            movie.cast_members.set(self.rng.sample(cast, self.rng.randint(3, 5)))
            movie.description = describe(movie)
            movie.trailer_url = movie.trailer_url or DEMO_TRAILERS[i % 2]
            movie.save(update_fields=['description', 'trailer_url'])
            for p in range(self.rng.choice([2, 3])):
                extra = MoviePoster(movie=movie, caption=['Still', 'Behind the scenes', 'Concept art'][p % 3], position=p + 1)
                extra.image.save(f'demo-{i}-{p}.jpg', self.poster(title, i * 31 + p + 1, (600, 400)), save=False)
                extra.save()
            movies.append(movie)
        return movies

    # ------------------------------------------------------------------------------------------------
    def make_users(self, count, days):
        """Demo customers with a growing registration curve (more sign-ups recently)."""
        existing = set(User.objects.filter(username__startswith='demo_').values_list('username', flat=True))
        users, joined = [], []
        total_days = days + 40
        for i in range(count):
            username = f'demo_user_{i:04d}'
            if username in existing:
                continue
            frac = self.rng.random() ** 0.6                                         # skew towards recent days
            when = self.now - timedelta(days=total_days * (1 - frac), hours=self.rng.random() * 24)
            first, last = self.rng.choice(FIRST), self.rng.choice(LAST)
            users.append(User(username=username, email=f'{username}@example.com', first_name=first, last_name=last,
                              password='!' + secrets.token_hex(8), date_joined=when, is_active=True))
            joined.append(when)
        User.objects.bulk_create(users, batch_size=1000)
        users = list(User.objects.filter(username__startswith='demo_user_').order_by('id'))
        # a few very active users, most book rarely
        weights = [self.rng.paretovariate(1.6) for _ in users]
        return users, weights

    def make_accounts(self, admin_pw, demo_pw):
        admin, _ = User.objects.get_or_create(username='admin', defaults={'email': 'admin@example.com', 'first_name': 'Demo',
                                                                           'last_name': 'Admin'})
        admin.is_staff = admin.is_superuser = True
        admin.set_password(admin_pw)
        admin.save()

        perms = Permission.objects.filter(content_type__app_label='dashboard', codename__in=['view_dashboard', 'export_reports'])
        group, _ = Group.objects.get_or_create(name='Dashboard Analysts')
        group.permissions.set(perms)
        analyst, _ = User.objects.get_or_create(username='analyst', defaults={'email': 'analyst@example.com'})
        analyst.is_staff = True
        analyst.set_password(demo_pw)
        analyst.save()
        analyst.groups.add(group)

        customer, _ = User.objects.get_or_create(username='customer', defaults={'email': 'customer@example.com',
                                                                                'first_name': 'Demo', 'last_name': 'Customer'})
        customer.set_password(demo_pw)
        customer.save()
        return {'admin': admin, 'analyst': analyst, 'customer': customer}

    # ------------------------------------------------------------------------------------------------
    def make_shows(self, screens, movies, days):
        today = timezone.localdate()
        first_day = today - timedelta(days=days)
        last_day = today + timedelta(days=21)
        popularity = {m.pk: self.rng.lognormvariate(0, 0.6) for m in movies}
        rows = []
        week_cursor = first_day
        while week_cursor <= last_day:                                              # each screen rotates its movies weekly
            week_end = min(week_cursor + timedelta(days=6), last_day)
            for screen in screens:
                released = [m for m in movies if m.release_date <= week_end]
                if not released:
                    continue
                lineup = self.rng.sample(released, min(len(released), 2))
                base = Decimal({'IMAX': 380, '3D': 260, '2D': 190}[screen.screen_format]) + self.rng.choice([0, 20, 40])
                for offset in range((week_end - week_cursor).days + 1):
                    day = week_cursor + timedelta(days=offset)
                    for si, slot in enumerate(SLOTS):
                        if si == 0 and self.rng.random() < 0.4:
                            continue                                                # fewer morning shows
                        movie = lineup[(si + offset) % len(lineup)]
                        if movie.release_date > day:
                            continue
                        start = timezone.make_aware(datetime.combine(day, slot), self.tz)
                        price = base + (30 if si >= 2 else 0) + (20 if day.weekday() >= 5 else 0)
                        rows.append(Show(movie=movie, screen=screen, start_time=start, price=price,
                                         total_seats=screen.rows * screen.seats_per_row))
            week_cursor = week_end + timedelta(days=1)
        Show.objects.bulk_create(rows, batch_size=2000)
        pk_by_key = Show.objects.values_list('id', 'movie_id', 'screen_id', 'start_time', 'price', 'total_seats')
        out = []
        for pk, movie_id, screen_id, start, price, seats in pk_by_key.iterator(chunk_size=5000):
            out.append({'pk': pk, 'movie': movie_id, 'screen': screen_id, 'start': start, 'price': price, 'seats': seats,
                        'pop': popularity[movie_id]})
        self.screen_rows = {s.pk: (s.rows, s.seats_per_row) for s in screens}
        return out

    # ------------------------------------------------------------------------------------------------
    def demand(self, show):
        local = show['start'].astimezone(self.tz)
        slot = SLOT_WEIGHT[min(range(4), key=lambda i: abs(SLOTS[i].hour * 60 + SLOTS[i].minute - (local.hour * 60 + local.minute)))]
        weekend = 1.45 if local.weekday() >= 5 else (1.15 if local.weekday() == 4 else 1.0)
        return show['pop'] * slot * weekend * self.rng.uniform(0.6, 1.4)

    def make_bookings(self, shows, users, weights, target_bookings, customer):
        rng = self.rng
        past = [s for s in shows if s['start'] <= self.now]
        future = [s for s in shows if s['start'] > self.now]
        target_paid_bookings = int(target_bookings * 0.96)
        mean_size = sum(a * b for a, b in zip(SIZE_CHOICES, SIZE_WEIGHTS)) / sum(SIZE_WEIGHTS)
        target_tickets = target_paid_bookings * mean_size * 0.97                    # confirmed + paid-then-cancelled
        weights_by_show = [self.demand(s) for s in past]
        capacities = [s['seats'] for s in past]
        # find k so that sum(min(capacity * 0.97, k * w)) ~ target_tickets
        lo, hi = 0.0, 1e6
        for _ in range(50):
            mid = (lo + hi) / 2
            if sum(min(c * 0.85, mid * w) for c, w in zip(capacities, weights_by_show)) < target_tickets:
                lo = mid
            else:
                hi = mid
        scale = hi
        user_cum, total_w = [], 0.0
        for w in weights:
            total_w += w
            user_cum.append(total_w)

        def pick_user():
            return users[min(bisect.bisect_left(user_cum, rng.random() * total_w), len(users) - 1)]

        hour_cum, acc = [], 0.0
        for w in HOUR_WEIGHT:
            acc += w
            hour_cum.append(acc)

        def pay_time(start):
            for _ in range(6):
                day = start.astimezone(self.tz).date() - timedelta(days=min(5, int(rng.expovariate(1.1))))
                hour = bisect.bisect_left(hour_cum, rng.random() * acc)
                cand = timezone.make_aware(datetime.combine(day, time(hour, rng.randint(0, 59), rng.randint(0, 59))), self.tz)
                if cand < start - timedelta(minutes=20) and cand < self.now - timedelta(minutes=5):
                    return cand
            return max(start - timedelta(hours=rng.randint(1, 20)), start - timedelta(days=1))

        bookings, meta = [], []                                                    # meta[i] = (kind, show, method)
        allocators = {}

        def allocate(show, count):
            """Seat labels for a booking, taken sequentially from a shuffled row order (no seat sold twice)."""
            state = allocators.get(show['pk'])
            rows_n, per_row = self.screen_rows[show['screen']]
            if state is None:
                order = list(range(rows_n))
                rng.shuffle(order)
                state = allocators[show['pk']] = [order, 0, 0]           # row order, current row index, next seat in row
            order, ri, col = state
            labels = []
            while len(labels) < count and ri < len(order):
                if not labels and col > 0 and per_row - col < count:
                    ri, col = ri + 1, 0                       # keep a party together: start a fresh row
                    continue
                labels.append(f'{row_label(order[ri])}{col + 1}')
                col += 1
                if col >= per_row:
                    ri, col = ri + 1, 0
            state[1], state[2] = ri, col
            return labels

        def sizes_for(tickets):
            out = []
            while tickets > 0:
                size = min(tickets, rng.choices(SIZE_CHOICES, SIZE_WEIGHTS)[0])
                out.append(size)
                tickets -= size
            return out

        n_paid = 0
        for show, w in zip(past, weights_by_show):
            tickets = int(min(show['seats'] * 0.85, scale * w) + rng.random())
            for size in sizes_for(tickets):
                labels = allocate(show, size)
                if len(labels) < size:
                    break
                paid_at = pay_time(show['start'])
                cancelled = rng.random() < 0.057
                booking = Booking(user=pick_user(), show_id=show['pk'], status=Booking.CANCELLED if cancelled else Booking.CONFIRMED,
                                  seat_count=size, seats_display=', '.join(labels), total_amount=show['price'] * size,
                                  booked_at=paid_at - timedelta(seconds=rng.randint(20, 110)),
                                  expires_at=paid_at + timedelta(seconds=rng.randint(10, 100)), confirmed_at=paid_at,
                                  ticket_email_status=Booking.EMAIL_SENT, ticket_emailed_at=paid_at + timedelta(seconds=5))
                if cancelled:
                    cancelled_at = min(paid_at + timedelta(hours=rng.randint(1, 36)), show['start'] - timedelta(hours=3))
                    booking.cancelled_at = max(cancelled_at, paid_at + timedelta(minutes=10))
                bookings.append(booking)
                meta.append(('cancelled' if cancelled else 'confirmed', show, rng.choice(METHODS)))
                n_paid += 1

        # a modest number of future bookings that really hold seats
        for show in future:
            if rng.random() < 0.6:
                for size in sizes_for(int(show['seats'] * rng.uniform(0.02, 0.45))):
                    labels = allocate(show, size)
                    if len(labels) < size:
                        break
                    paid_at = self.now - timedelta(minutes=rng.randint(10, 60 * 24 * 3))
                    bookings.append(Booking(user=pick_user(), show_id=show['pk'], status=Booking.CONFIRMED, seat_count=size,
                                            seats_display=', '.join(labels), total_amount=show['price'] * size,
                                            booked_at=paid_at - timedelta(seconds=60), expires_at=paid_at + timedelta(seconds=60),
                                            confirmed_at=paid_at, ticket_email_status=Booking.EMAIL_SENT,
                                            ticket_emailed_at=paid_at + timedelta(seconds=5)))
                    meta.append(('confirmed', show, rng.choice(METHODS)))

        # bookings that never became paid (failed / expired / abandoned): ~4 % of the total
        unpaid_target = max(10, int(target_bookings * 0.04))
        for _ in range(unpaid_target):
            show = past[rng.randrange(len(past))]
            booked_at = pay_time(show['start'])
            status = rng.choices([Booking.FAILED, Booking.EXPIRED, Booking.CANCELLED], [3, 5, 2])[0]
            size = rng.choice([1, 2, 2, 3, 4])
            bookings.append(Booking(user=pick_user(), show_id=show['pk'], status=status, seat_count=size,
                                    seats_display='', total_amount=show['price'] * size, booked_at=booked_at,
                                    expires_at=booked_at + timedelta(minutes=2),
                                    cancelled_at=booked_at + timedelta(seconds=40) if status == Booking.CANCELLED else None))
            meta.append(('unpaid-' + status, show, rng.choice(METHODS)))

        # the demo customer gets a visible history
        for _ in range(6):
            show = past[rng.randrange(len(past) // 2, len(past))]
            paid_at = pay_time(show['start'])
            bookings.append(Booking(user=customer, show_id=show['pk'], status=Booking.CONFIRMED, seat_count=2,
                                    seats_display='Z1, Z2', total_amount=show['price'] * 2, booked_at=paid_at - timedelta(seconds=45),
                                    expires_at=paid_at + timedelta(seconds=75), confirmed_at=paid_at,
                                    ticket_email_status=Booking.EMAIL_SENT, ticket_emailed_at=paid_at))
            meta.append(('confirmed', show, 'upi'))

        with self.keep_timestamps(Booking):
            Booking.objects.bulk_create(bookings, batch_size=5000)
        self.stdout.write(f'  {len(bookings):,} bookings inserted')

        # payments and refunds
        payments, refund_for = [], []
        counter = 0
        for booking, (kind, show, method) in zip(bookings, meta):
            counter += 1
            if kind in ('confirmed', 'cancelled'):
                payments.append(Payment(
                    booking=booking, razorpay_order_id=f'order_demo_{booking.pk:09d}', razorpay_payment_id=f'pay_demo_{booking.pk:09d}',
                    transaction_id=f'pay_demo_{booking.pk:09d}', amount=booking.total_amount, method=method,
                    status=Payment.REFUNDED if kind == 'cancelled' else Payment.SUCCESS, created_at=booking.booked_at,
                    updated_at=booking.confirmed_at, paid_at=booking.confirmed_at))
                refund_for.append(kind == 'cancelled')
            elif kind == 'unpaid-failed' or (kind == 'unpaid-cancelled' and counter % 2):
                payments.append(Payment(
                    booking=booking, razorpay_order_id=f'order_demo_{booking.pk:09d}', transaction_id=f'order_demo_{booking.pk:09d}',
                    amount=booking.total_amount, method=method,
                    status=Payment.FAILED if kind == 'unpaid-failed' else Payment.CANCELLED,
                    failure_reason='Payment failed at bank' if kind == 'unpaid-failed' else 'Payment cancelled by user',
                    created_at=booking.booked_at, updated_at=booking.booked_at))
                refund_for.append(False)
        with self.keep_timestamps(Payment):
            Payment.objects.bulk_create(payments, batch_size=5000)
        refunds = [Refund(payment=p, amount=p.amount, status=Refund.PROCESSED, reason='Booking cancelled by user',
                          razorpay_refund_id=f'rfnd_demo_{p.pk:09d}', created_at=p.paid_at + timedelta(hours=1),
                          processed_at=p.paid_at + timedelta(hours=1, minutes=2))
                   for p, is_refund in zip(payments, refund_for) if is_refund]
        # a few refunds still in flight, so the dashboard shows every status
        for r in refunds[-4:-1]:
            r.status, r.processed_at, r.razorpay_refund_id = Refund.PENDING, None, None
        with self.keep_timestamps(Refund):
            Refund.objects.bulk_create(refunds, batch_size=5000)
        self.stdout.write(f'  {len(payments):,} payments, {len(refunds):,} refunds inserted')

        self.make_future_seats(future, bookings, meta)
        return {'bookings': len(bookings), 'confirmed': sum(1 for m in meta if m[0] == 'confirmed'),
                'cancelled': sum(1 for m in meta if m[0] == 'cancelled'), 'unpaid': sum(1 for m in meta if m[0].startswith('unpaid')),
                'payments': len(payments), 'refunds': len(refunds)}

    def make_future_seats(self, future, bookings, meta):
        """Seat rows exist only for shows that have not happened yet (that is when the seat map is used)."""
        by_show = defaultdict(list)
        for booking, (kind, show, _) in zip(bookings, meta):
            if kind == 'confirmed' and show['start'] > self.now:
                by_show[show['pk']].append(booking)
        seats = []
        for show in future:
            rows_n, per_row = self.screen_rows[show['screen']]
            owner = {}
            for b in by_show.get(show['pk'], []):
                for label in b.seats_display.split(', '):
                    owner[label] = b.pk
            for r in range(rows_n):
                for n in range(1, per_row + 1):
                    label = f'{row_label(r)}{n}'
                    booked = label in owner
                    seats.append(Seat(show_id=show['pk'], seat_number=label, row=row_label(r), number=n,
                                      status=Seat.BOOKED if booked else Seat.AVAILABLE, booking_id=owner.get(label)))
        Seat.objects.bulk_create(seats, batch_size=5000)
        self.stdout.write(f'  {len(seats):,} seat rows for upcoming shows')

    # ------------------------------------------------------------------------------------------------
    def make_reviews(self, movies):
        """Verified reviews from people who really watched (a sample of finished confirmed bookings)."""
        rows = (Booking.objects.filter(status=Booking.CONFIRMED, show__start_time__lt=self.now)
                .order_by('?').values_list('id', 'user_id', 'show__movie_id', 'show__start_time')[:4000])
        seen, reviews = set(), []
        texts = ['Loved it!', 'Great watch with family.', 'Decent, a bit long.', 'Superb performances.', 'Loved the music.',
                 'Not what I expected.', 'Worth the ticket.', '']
        for bid, uid, mid, start in rows:
            if (mid, uid) in seen or self.rng.random() > 0.25:
                continue
            seen.add((mid, uid))
            when = start + timedelta(hours=self.rng.randint(4, 72))
            reviews.append(Review(movie_id=mid, user_id=uid, booking_id=bid, rating=self.rng.choices(range(1, 11), [1, 1, 2, 3, 6, 9, 14, 16, 12, 8])[0],
                                  text=self.rng.choice(texts), is_verified=True, created_at=when, updated_at=when))
        with self.keep_timestamps(Review):
            Review.objects.bulk_create(reviews, batch_size=2000)
        for row in Review.objects.filter(is_hidden=False).values('movie_id').annotate(avg=Avg('rating'), n=Count('id')):
            Movie.objects.filter(pk=row['movie_id']).update(rating=round(row['avg'], 1), rating_count=row['n'])
        self.stdout.write(f'  {len(reviews):,} verified reviews, movie ratings updated')

    def make_recently_viewed(self, customer, movies):
        for movie in self.rng.sample(movies, 5):
            RecentlyViewed.objects.update_or_create(user=customer, movie=movie)

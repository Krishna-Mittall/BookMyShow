import threading
from datetime import timedelta

from django.db import connection
from django.test import TestCase, TransactionTestCase
from django.utils import timezone

from bookmyseat.testing import make_show, make_user
from movies.models import Booking, Seat
from movies.seat_service import (SeatError, SeatUnavailable, ShowClosed, release_expired_holds, release_booking,
                                 reserve_seats, seat_states)


class ReserveTests(TestCase):
    def setUp(self):
        self.show = make_show(rows=3, seats_per_row=4, price=250)
        self.alice, self.bob = make_user('alice'), make_user('bob')
        self.ids = list(self.show.seats.order_by('id').values_list('id', flat=True))

    def test_show_creates_seat_grid_from_screen_layout(self):
        self.assertEqual(self.show.seats.count(), 12)
        self.assertEqual(self.show.total_seats, 12)
        self.assertEqual(sorted(self.show.seats.values_list('seat_number', flat=True))[:3], ['A1', 'A2', 'A3'])

    def test_reserve_holds_seats_for_two_minutes_and_prices_booking(self):
        booking = reserve_seats(self.alice, self.show, self.ids[:2])
        self.assertEqual(booking.status, Booking.PENDING)
        self.assertEqual(booking.seat_count, 2)
        self.assertEqual(booking.total_amount, 500)
        self.assertEqual(booking.seats_display, 'A1, A2')
        hold = (booking.expires_at - timezone.now()).total_seconds()
        self.assertTrue(115 < hold <= 120, hold)
        seats = Seat.objects.filter(id__in=self.ids[:2])
        self.assertTrue(all(s.status == Seat.RESERVED and s.reserved_by == self.alice for s in seats))

    def test_other_user_cannot_take_held_seats(self):
        reserve_seats(self.alice, self.show, self.ids[:2])
        with self.assertRaises(SeatUnavailable) as ctx:
            reserve_seats(self.bob, self.show, [self.ids[1], self.ids[2]])
        self.assertEqual(ctx.exception.seat_numbers, ['A2'])
        # bob's partial request must not have held A3
        self.assertEqual(Seat.objects.get(id=self.ids[2]).status, Seat.AVAILABLE)
        self.assertFalse(Booking.objects.filter(user=self.bob).exists())

    def test_expired_hold_is_free_immediately_even_before_cleanup(self):
        reserve_seats(self.alice, self.show, self.ids[:2])
        Seat.objects.filter(id__in=self.ids[:2]).update(reserved_until=timezone.now() - timedelta(seconds=1))
        Booking.objects.filter(user=self.alice).update(expires_at=timezone.now() - timedelta(seconds=1))
        booking = reserve_seats(self.bob, self.show, self.ids[:2])
        self.assertEqual(booking.user, self.bob)
        self.assertEqual(Booking.objects.get(user=self.alice).status, Booking.EXPIRED)

    def test_release_expired_holds_sweep(self):
        reserve_seats(self.alice, self.show, self.ids[:3])
        past = timezone.now() - timedelta(seconds=5)
        Seat.objects.filter(id__in=self.ids[:3]).update(reserved_until=past)
        Booking.objects.update(expires_at=past)
        expired, released = release_expired_holds()
        self.assertEqual((expired, released), (1, 3))
        self.assertEqual(self.show.seats.filter(status=Seat.AVAILABLE).count(), 12)
        self.assertEqual(release_expired_holds(), (0, 0))      # idempotent

    def test_modify_selection_replaces_hold_and_keeps_one_booking(self):
        first = reserve_seats(self.alice, self.show, self.ids[:2])
        second = reserve_seats(self.alice, self.show, [self.ids[1], self.ids[5]])
        self.assertEqual(first.pk, second.pk)
        self.assertEqual(Booking.objects.filter(user=self.alice).count(), 1)
        self.assertEqual(second.seats_display, 'A2, B2')
        self.assertEqual(second.total_amount, 500)
        self.assertEqual(Seat.objects.get(id=self.ids[0]).status, Seat.AVAILABLE)   # dropped seat released
        self.assertEqual(Seat.objects.get(id=self.ids[5]).status, Seat.RESERVED)
        # and someone else can now take the released seat
        reserve_seats(self.bob, self.show, [self.ids[0]])

    def test_cannot_book_started_show_or_foreign_seats(self):
        started = make_show(hours_from_now=-1, theater='Old', rows=1, seats_per_row=2)
        with self.assertRaises(ShowClosed):
            reserve_seats(self.alice, started, list(started.seats.values_list('id', flat=True)))
        other = make_show(theater='Other', rows=1, seats_per_row=2)
        with self.assertRaises(SeatError):
            reserve_seats(self.alice, self.show, list(other.seats.values_list('id', flat=True)))

    def test_validation_errors(self):
        with self.assertRaises(SeatError):
            reserve_seats(self.alice, self.show, [])
        with self.assertRaises(SeatError):
            reserve_seats(self.alice, self.show, ['abc'])

    def test_any_number_of_seats_can_be_booked_at_once(self):
        all_ids = list(self.show.seats.values_list('id', flat=True))
        booking = reserve_seats(self.alice, self.show, all_ids)
        self.assertEqual(booking.seat_count, len(all_ids))
        self.assertEqual(booking.total_amount, self.show.price * len(all_ids))
        booking.seats_display = ', '.join(f'A{i}' for i in range(1, 121))     # far longer than 255 characters
        booking.save()
        booking.refresh_from_db()
        self.assertTrue(booking.seats_display.endswith('A120'))

    def test_release_booking_frees_seats_and_is_idempotent(self):
        booking = reserve_seats(self.alice, self.show, self.ids[:2])
        release_booking(booking.pk, Booking.CANCELLED)
        release_booking(booking.pk, Booking.FAILED)            # second call changes nothing
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.CANCELLED)
        self.assertEqual(self.show.seats.filter(status=Seat.AVAILABLE).count(), 12)

    def test_seat_states_for_map(self):
        reserve_seats(self.alice, self.show, self.ids[:1])
        Seat.objects.filter(id=self.ids[1]).update(status=Seat.BOOKED)
        mine = dict((s.id, st) for s, st in seat_states(self.show, self.alice))
        theirs = dict((s.id, st) for s, st in seat_states(self.show, self.bob))
        self.assertEqual((mine[self.ids[0]], mine[self.ids[1]], mine[self.ids[2]]), ('mine', 'booked', 'available'))
        self.assertEqual(theirs[self.ids[0]], 'reserved')


class SeatViewTests(TestCase):
    def setUp(self):
        self.show = make_show(rows=2, seats_per_row=3)
        self.user = make_user('alice')
        self.ids = list(self.show.seats.order_by('id').values_list('id', flat=True))

    def test_seat_page_requires_login(self):
        resp = self.client.get(f'/movies/theater/{self.show.id}/seats/book/')
        self.assertEqual(resp.status_code, 302)
        self.assertIn('/login/', resp['Location'])

    def test_post_reserves_and_redirects_to_checkout(self):
        self.client.force_login(self.user)
        resp = self.client.post(f'/movies/theater/{self.show.id}/seats/book/', {'seats': self.ids[:2]})
        booking = Booking.objects.get(user=self.user)
        self.assertRedirects(resp, f'/payments/checkout/{booking.booking_id}/', fetch_redirect_response=False)

    def test_conflict_shows_message_and_goes_back(self):
        reserve_seats(make_user('bob'), self.show, self.ids[:1])
        self.client.force_login(self.user)
        resp = self.client.post(f'/movies/theater/{self.show.id}/seats/book/', {'seats': self.ids[:2]}, follow=True)
        self.assertContains(resp, 'A1 was just taken')

    def test_status_endpoint_json(self):
        self.client.force_login(self.user)
        reserve_seats(self.user, self.show, self.ids[:1])
        data = self.client.get(f'/movies/theater/{self.show.id}/seats/status/').json()
        self.assertEqual(data['seats'][str(self.ids[0])], 'mine')
        self.assertEqual(data['counts'], {'available': 5, 'reserved': 0, 'booked': 0, 'mine': 1})
        self.assertTrue(0 < data['hold_seconds'] <= 120)


class ConcurrencyTests(TransactionTestCase):
    """Real threads, real row locks (PostgreSQL). Nobody may ever get a seat somebody else holds."""

    def _run(self, jobs):
        errors, results, barrier = [], [], threading.Barrier(len(jobs))

        def worker(user, show, seat_ids):
            try:
                barrier.wait()
                results.append(('ok', reserve_seats(user, show, seat_ids).pk))
            except SeatUnavailable:
                results.append(('lost', None))
            except Exception as exc:                           # deadlocks, integrity errors ... must not happen
                errors.append(repr(exc))
            finally:
                connection.close()

        threads = [threading.Thread(target=worker, args=job) for job in jobs]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        return results, errors

    def test_many_users_same_seats_exactly_one_winner(self):
        show = make_show(rows=2, seats_per_row=5)
        ids = list(show.seats.order_by('id').values_list('id', flat=True))[:3]
        users = [make_user(f'u{i}') for i in range(12)]
        results, errors = self._run([(u, show, ids) for u in users])
        self.assertEqual(errors, [])
        self.assertEqual(sum(1 for r, _ in results if r == 'ok'), 1)
        self.assertEqual(sum(1 for r, _ in results if r == 'lost'), 11)
        held = Seat.objects.filter(show=show, status=Seat.RESERVED)
        self.assertEqual(held.count(), 3)
        self.assertEqual(held.values('booking').distinct().count(), 1)

    def test_overlapping_selections_never_double_book_or_deadlock(self):
        show = make_show(rows=1, seats_per_row=10)
        ids = list(show.seats.order_by('id').values_list('id', flat=True))
        jobs = []
        for i in range(16):
            start = (i * 2) % 8
            chosen = ids[start:start + 3]
            if i % 2:
                chosen = list(reversed(chosen))                 # opposite order -> classic deadlock pattern
            jobs.append((make_user(f'p{i}'), show, chosen))
        results, errors = self._run(jobs)
        self.assertEqual(errors, [])
        # every seat belongs to at most one booking and every booking's seats are exactly its own
        for booking in Booking.objects.filter(status=Booking.PENDING):
            self.assertEqual(Seat.objects.filter(booking=booking).count(), booking.seat_count)
        total_held = Seat.objects.filter(show=show, status=Seat.RESERVED).count()
        self.assertEqual(total_held, sum(b.seat_count for b in Booking.objects.filter(status=Booking.PENDING)))

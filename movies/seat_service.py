"""Seat reservation logic (Task 5).

Rules
-----
* A seat is ``available``, ``reserved`` (held for SEAT_HOLD_SECONDS by one user) or ``booked``.
* Every state change happens inside ``transaction.atomic()`` and takes row locks with
  ``select_for_update()``; seats are always locked in primary-key order so two users picking
  overlapping seats can never deadlock, and the loser simply gets ``SeatUnavailable``.
* A hold that has run out is treated as free immediately (``reserved_until <= now``) - the
  periodic Celery task and the helpers below only tidy the rows, correctness never depends on them.
"""
import re
from decimal import Decimal

from django.conf import settings
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q
from django.utils import timezone
from datetime import timedelta

from .models import Booking, Seat, Show

MAX_SEATS_PER_BOOKING = 10


class SeatError(Exception):
    """Base class, message is safe to show to the user."""


class SeatUnavailable(SeatError):
    def __init__(self, seat_numbers):
        self.seat_numbers = seat_numbers
        super().__init__('Sorry, %s %s just taken. Please pick other seats.' % (
            ', '.join(seat_numbers), 'was' if len(seat_numbers) == 1 else 'were'))


class ShowClosed(SeatError):
    pass


def _natural_key(seat_number):
    match = re.match(r'^([A-Za-z]+)(\d+)', seat_number)
    return (match.group(1), int(match.group(2)), seat_number) if match else (seat_number, 0, seat_number)


def _free_for(seat, own_booking, now):
    """Can this (locked) seat be taken by the user who owns ``own_booking`` (or no booking yet)?"""
    if seat.status == Seat.AVAILABLE:
        return True
    if seat.status == Seat.RESERVED:
        if own_booking is not None and seat.booking_id == own_booking.pk:
            return True                                   # the user's own hold being modified
        return seat.reserved_until is not None and seat.reserved_until <= now   # someone else's hold ran out
    return False                                          # booked


def hold_expiry(now=None):
    return (now or timezone.now()) + timedelta(seconds=settings.SEAT_HOLD_SECONDS)


def release_expired_holds(show=None, now=None):
    """Return seats whose hold ran out to the pool and expire their pending bookings.

    Safe to call from anywhere, any time, concurrently: both statements re-check their WHERE
    clause after waiting for a row lock, so a hold that was just renewed is left alone.
    """
    now = now or timezone.now()
    with transaction.atomic():
        bookings = Booking.objects.filter(status=Booking.PENDING, expires_at__lte=now)
        seats = Seat.objects.filter(status=Seat.RESERVED, reserved_until__lte=now)
        if show is not None:
            bookings = bookings.filter(show=show)
            seats = seats.filter(show=show)
        # skip_locked: rows another transaction is working on right now are not ours to touch
        booking_ids = list(bookings.select_for_update(skip_locked=True).order_by('id').values_list('id', flat=True))
        expired_bookings = Booking.objects.filter(id__in=booking_ids).update(status=Booking.EXPIRED)
        seat_ids = list(seats.select_for_update(skip_locked=True).order_by('id').values_list('id', flat=True))
        released = Seat.objects.filter(id__in=seat_ids).update(
            status=Seat.AVAILABLE, reserved_by=None, reserved_until=None, booking=None)
    return expired_bookings, released


def reserve_seats(user, show, seat_ids):
    """Hold ``seat_ids`` for ``user`` and return the pending Booking.

    Calling it again for the same show *modifies* the selection: the old hold is replaced by
    the new one atomically (seats dropped from the selection are released in the same transaction).
    """
    try:
        seat_ids = sorted({int(pk) for pk in seat_ids})
    except (TypeError, ValueError):
        raise SeatError('Invalid seat selection.')
    if not seat_ids:
        raise SeatError('Please select at least one seat.')
    if len(seat_ids) > MAX_SEATS_PER_BOOKING:
        raise SeatError(f'You can book at most {MAX_SEATS_PER_BOOKING} seats at a time.')

    now = timezone.now()
    with transaction.atomic():
        # Serialise reservations of one user so a user never ends up with two pending bookings per show.
        User.objects.select_for_update().get(pk=user.pk)
        show = Show.objects.select_related('movie', 'screen__theater').get(pk=show.pk)
        if show.start_time <= now:
            raise ShowClosed('This show has already started.')

        release_expired_holds(show, now)
        existing = (Booking.objects.select_for_update()
                    .filter(user=user, show=show, status=Booking.PENDING).first())

        lock_filter = Q(id__in=seat_ids)
        if existing:
            lock_filter |= Q(booking=existing)
        # one locking query, ordered by pk -> consistent lock order for every request
        locked = list(Seat.objects.select_for_update().filter(show=show).filter(lock_filter).order_by('id'))
        wanted = [seat for seat in locked if seat.id in seat_ids]
        if len(wanted) != len(seat_ids):
            raise SeatError('One or more selected seats do not belong to this show.')

        unavailable = [seat.seat_number for seat in wanted if not _free_for(seat, existing, now)]
        if unavailable:
            raise SeatUnavailable(sorted(unavailable, key=_natural_key))

        if existing:
            for seat in locked:
                if seat.id not in seat_ids and seat.booking_id == existing.pk:
                    seat.status, seat.reserved_by, seat.reserved_until, seat.booking = Seat.AVAILABLE, None, None, None
                    seat.save(update_fields=['status', 'reserved_by', 'reserved_until', 'booking'])
            booking = existing
        else:
            booking = Booking.objects.create(user=user, show=show)

        expires = hold_expiry(now)
        for seat in wanted:
            seat.status, seat.reserved_by, seat.reserved_until, seat.booking = Seat.RESERVED, user, expires, booking
            seat.save(update_fields=['status', 'reserved_by', 'reserved_until', 'booking'])

        booking.seat_count = len(wanted)
        booking.seats_display = ', '.join(sorted((s.seat_number for s in wanted), key=_natural_key))
        booking.total_amount = (show.price * Decimal(len(wanted))).quantize(Decimal('0.01'))
        booking.expires_at = expires
        booking.save(update_fields=['seat_count', 'seats_display', 'total_amount', 'expires_at'])
    return booking


def release_booking(booking_pk, new_status):
    """Release the seats of a *pending* booking and mark it ``new_status``. Idempotent."""
    now = timezone.now()
    with transaction.atomic():
        booking = Booking.objects.select_for_update().get(pk=booking_pk)
        if booking.status != Booking.PENDING:
            return booking
        list(Seat.objects.select_for_update().filter(booking=booking).order_by('id'))  # lock in pk order
        Seat.objects.filter(booking=booking, status=Seat.RESERVED).update(
            status=Seat.AVAILABLE, reserved_by=None, reserved_until=None, booking=None)
        booking.status = new_status
        if new_status == Booking.CANCELLED:
            booking.cancelled_at = now
        booking.save(update_fields=['status', 'cancelled_at'])
    return booking


def release_confirmed_seats(booking):
    """Free the seats of a confirmed booking after a user cancellation. Caller holds the transaction."""
    list(Seat.objects.select_for_update().filter(booking=booking).order_by('id'))
    Seat.objects.filter(booking=booking).update(
        status=Seat.AVAILABLE, reserved_by=None, reserved_until=None, booking=None)


def active_hold(user, show):
    """The user's current, unexpired pending booking for this show (or None)."""
    if not user.is_authenticated:
        return None
    return (Booking.objects.filter(user=user, show=show, status=Booking.PENDING, expires_at__gt=timezone.now())
            .first())


def seat_states(show, user=None, now=None):
    """[(seat, state)] with state in available / reserved / booked / mine, for the seat map and the live poll."""
    now = now or timezone.now()
    states = []
    for seat in Seat.objects.filter(show=show).only(
            'id', 'seat_number', 'row', 'number', 'status', 'reserved_by_id', 'reserved_until').order_by('row', 'number'):
        if seat.status == Seat.BOOKED:
            state = 'booked'
        elif seat.status == Seat.RESERVED and seat.reserved_until and seat.reserved_until > now:
            state = 'mine' if (user is not None and user.is_authenticated and seat.reserved_by_id == user.id) else 'reserved'
        else:
            state = 'available'
        states.append((seat, state))
    return states

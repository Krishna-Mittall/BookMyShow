"""Payment workflow (Task 4). Everything that changes money or booking state lives here.

Lock order is always  Payment -> Booking -> Seats (by pk)  so concurrent callbacks, webhooks and
seat reservations serialise instead of deadlocking.

The central function is :func:`confirm_booking_payment`. It is **idempotent**: the browser callback,
the ``payment.captured`` webhook and a Razorpay webhook retry may all arrive for the same payment,
in any order or at the same time, and still produce exactly one confirmed booking.
"""
import logging
from collections import namedtuple

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from movies.models import Booking, Seat
from movies.seat_service import _free_for
from movies.tasks import queue_ticket_email

from . import gateway
from .models import Payment, Refund

logger = logging.getLogger(__name__)

Result = namedtuple('Result', 'booking payment outcome')
CONFIRMED, DUPLICATE, REFUNDING, IGNORED = 'confirmed', 'duplicate', 'refunding', 'ignored'


class PaymentError(Exception):
    """Message is safe to show to the user."""


# --------------------------------------------------------------------------------------
# Creating the order
# --------------------------------------------------------------------------------------

def start_payment(booking):
    """Return the open Payment (Razorpay order) for a pending booking, creating one if needed."""
    booking = Booking.objects.select_related('show__movie').get(pk=booking.pk)
    if booking.status != Booking.PENDING or not booking.hold_active:
        raise PaymentError('Your seat hold has expired. Please select your seats again.')

    existing = booking.payments.filter(status=Payment.CREATED, amount=booking.total_amount).first()
    if existing:
        return existing

    order = gateway.create_order(
        booking.total_amount, receipt=booking.booking_id,
        notes={'booking_id': booking.booking_id, 'movie': booking.show.movie.name[:60]})
    return Payment.objects.create(
        booking=booking, razorpay_order_id=order['id'], transaction_id=order['id'],
        amount=booking.total_amount, currency=order.get('currency', 'INR'),
        attempt=booking.payments.count() + 1)


# --------------------------------------------------------------------------------------
# Success
# --------------------------------------------------------------------------------------

def _claim_seats(booking, now):
    """Lock the seats this booking is supposed to own; re-acquire them if the hold was lost.

    Returns (seats, ok). ``ok`` is False when someone else holds / booked any of them.
    """
    labels = [label.strip() for label in booking.seats_display.split(',') if label.strip()]
    candidates = list(Seat.objects.select_for_update()
                      .filter(Q(booking=booking) | Q(show=booking.show, seat_number__in=labels))
                      .order_by('id'))
    seats = [seat for seat in candidates if seat.show_id == booking.show_id and seat.seat_number in labels]
    if not labels or len(seats) != len(labels):
        return seats, False
    for seat in seats:
        if seat.booking_id == booking.pk:
            continue                                       # still ours
        if not _free_for(seat, None, now):
            return seats, False                            # booked / held by somebody else
    return seats, True


def confirm_booking_payment(payment_pk, razorpay_payment_id, signature='', method='', amount_paise=None):
    """Mark a payment successful and confirm its booking - exactly once.

    Outcomes: ``confirmed`` (booking confirmed now), ``duplicate`` (already processed, nothing changed),
    ``refunding`` (money arrived but the seats can no longer be given to this booking; refund queued).
    """
    now = timezone.now()
    refund_pk = None
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_pk)
        booking = Booking.objects.select_for_update().select_related('show__movie').get(pk=payment.booking_id)

        if payment.status in (Payment.SUCCESS, Payment.REFUNDED):
            return Result(booking, payment, DUPLICATE)
        if amount_paise is not None and amount_paise != gateway.to_paise(payment.amount):
            logger.error('Amount mismatch for %s: gateway=%s expected=%s', payment.razorpay_order_id,
                         amount_paise, gateway.to_paise(payment.amount))
            return Result(booking, payment, IGNORED)

        payment.razorpay_payment_id = razorpay_payment_id
        payment.transaction_id = razorpay_payment_id
        payment.razorpay_signature = signature or ''
        payment.method = method or payment.method
        payment.status = Payment.SUCCESS
        payment.failure_reason = ''
        payment.paid_at = now
        payment.save()

        if booking.status == Booking.CONFIRMED or payment.amount != booking.total_amount:
            ok, seats = False, []            # second payment for a booking that is already paid / amount changed
        elif booking.show.start_time <= now:
            ok, seats = False, []
        else:
            seats, ok = _claim_seats(booking, now)

        if ok:
            Seat.objects.filter(id__in=[seat.id for seat in seats]).update(
                status=Seat.BOOKED, reserved_by=None, reserved_until=None, booking=booking)
            booking.status = Booking.CONFIRMED
            booking.confirmed_at = now
            booking.expires_at = None
            booking.cancelled_at = None
            booking.save(update_fields=['status', 'confirmed_at', 'expires_at', 'cancelled_at'])
            transaction.on_commit(lambda: queue_ticket_email(booking.pk))
            outcome = CONFIRMED
        else:
            refund = Refund.objects.create(
                payment=payment, amount=payment.amount,
                reason='Seats were no longer available when the payment arrived' if booking.status != Booking.CONFIRMED
                else 'Duplicate payment for an already confirmed booking')
            refund_pk = refund.pk
            outcome = REFUNDING

    if refund_pk:
        issue_refund(refund_pk)
    return Result(booking, payment, outcome)


# --------------------------------------------------------------------------------------
# Failure / cancellation
# --------------------------------------------------------------------------------------

def fail_payment(payment_pk, reason='', razorpay_payment_id=None, cancelled=False):
    """Record a failed / cancelled attempt and release the seats of its still-pending booking.

    A payment that already succeeded is never downgraded (the failure report may be stale).
    """
    now = timezone.now()
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment_pk)
        booking = Booking.objects.select_for_update().get(pk=payment.booking_id)
        if payment.status in (Payment.SUCCESS, Payment.REFUNDED):
            return payment
        payment.status = Payment.CANCELLED if cancelled else Payment.FAILED
        payment.failure_reason = (reason or ('Payment cancelled by user' if cancelled else 'Payment failed'))[:255]
        if razorpay_payment_id and not payment.razorpay_payment_id:
            if not Payment.objects.filter(razorpay_payment_id=razorpay_payment_id).exists():
                payment.razorpay_payment_id = razorpay_payment_id
                payment.transaction_id = razorpay_payment_id
        payment.save()

        if booking.status == Booking.PENDING:
            list(Seat.objects.select_for_update().filter(booking=booking).order_by('id'))
            Seat.objects.filter(booking=booking, status=Seat.RESERVED).update(
                status=Seat.AVAILABLE, reserved_by=None, reserved_until=None, booking=None)
            booking.status = Booking.CANCELLED if cancelled else Booking.FAILED
            if cancelled:
                booking.cancelled_at = now
            booking.save(update_fields=['status', 'cancelled_at'])
    return payment


# --------------------------------------------------------------------------------------
# Cancellation of a paid booking + refunds
# --------------------------------------------------------------------------------------

def cancel_confirmed_booking(booking_pk, user):
    """User cancels a confirmed booking before the cut-off: seats are freed and the money refunded."""
    now = timezone.now()
    refund_pk = None
    with transaction.atomic():
        booking = Booking.objects.select_for_update().select_related('show').get(pk=booking_pk, user=user)
        if booking.status != Booking.CONFIRMED:
            raise PaymentError('Only confirmed bookings can be cancelled.')
        if not booking.can_cancel:
            raise PaymentError('This booking can no longer be cancelled.')
        list(Seat.objects.select_for_update().filter(booking=booking).order_by('id'))
        Seat.objects.filter(booking=booking).update(
            status=Seat.AVAILABLE, reserved_by=None, reserved_until=None, booking=None)
        booking.status = Booking.CANCELLED
        booking.cancelled_at = now
        booking.save(update_fields=['status', 'cancelled_at'])
        payment = booking.payments.select_for_update().filter(status=Payment.SUCCESS).first()
        if payment:
            refund_pk = Refund.objects.create(payment=payment, amount=payment.amount,
                                              reason='Cancelled by user').pk
    if refund_pk:
        issue_refund(refund_pk)
    return booking


def issue_refund(refund_pk):
    """Ask Razorpay to refund. Idempotent; a failed API call leaves the row pending for the retry task."""
    with transaction.atomic():
        refund = Refund.objects.select_for_update().select_related('payment').get(pk=refund_pk)
        if refund.status == Refund.PROCESSED or refund.razorpay_refund_id:
            return refund
        payment = refund.payment
        try:
            data = gateway.refund_payment(payment.razorpay_payment_id, refund.amount,
                                          notes={'booking_id': payment.booking.booking_id, 'reason': refund.reason[:100]})
        except gateway.GatewayError as exc:
            logger.warning('Refund %s not issued yet: %s', refund.pk, exc)
            return refund
        refund.razorpay_refund_id = data.get('id')
        if data.get('status') == 'processed':
            refund.status = Refund.PROCESSED
            refund.processed_at = timezone.now()
            Payment.objects.filter(pk=payment.pk).update(status=Payment.REFUNDED)
        refund.save()
    return refund


def retry_pending_refunds():
    count = 0
    # refunds of seeded demo payments (pay_demo_*) never existed at Razorpay, so there is nothing to retry
    pending = (Refund.objects.filter(status=Refund.PENDING, razorpay_refund_id__isnull=True)
               .exclude(payment__razorpay_payment_id__startswith='pay_demo_'))
    for refund in pending:
        issue_refund(refund.pk)
        count += 1
    return count


def mark_refund(razorpay_refund_id, payment_id, status):
    """Apply a refund.processed / refund.failed webhook."""
    with transaction.atomic():
        refund = (Refund.objects.select_for_update().filter(razorpay_refund_id=razorpay_refund_id).first()
                  or Refund.objects.select_for_update().filter(payment__razorpay_payment_id=payment_id,
                                                               razorpay_refund_id__isnull=True).first())
        if refund is None:
            return None
        refund.razorpay_refund_id = razorpay_refund_id
        refund.status = status
        if status == Refund.PROCESSED:
            refund.processed_at = timezone.now()
            Payment.objects.filter(pk=refund.payment_id).update(status=Payment.REFUNDED)
        refund.save()
    return refund

import json
import logging

from django.conf import settings
from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from movies.models import Booking, Seat
from movies.seat_service import (SeatError, release_booking, release_expired_holds, reserve_seats)

from . import gateway
from .models import Payment, Refund, WebhookEvent
from .services import (CONFIRMED, PaymentError, cancel_confirmed_booking, confirm_booking_payment, fail_payment,
                       mark_refund, start_payment)

logger = logging.getLogger(__name__)


def _own_booking(request, booking_id):
    return get_object_or_404(
        Booking.objects.select_related('show__movie', 'show__screen__theater__city'),
        booking_id=booking_id, user=request.user)


def _json_body(request):
    try:
        return json.loads(request.body or b'{}')
    except ValueError:
        return {}


# --------------------------------------------------------------------------------------
# Checkout
# --------------------------------------------------------------------------------------

@login_required(login_url='/login/')
def checkout(request, booking_id):
    booking = _own_booking(request, booking_id)
    release_expired_holds(booking.show)
    booking.refresh_from_db()

    if booking.status == Booking.CONFIRMED:
        return redirect('payment_success', booking_id=booking.booking_id)
    if booking.status != Booking.PENDING or not booking.hold_active:
        return render(request, 'payments/status.html', {'booking': booking})

    try:
        payment = start_payment(booking)
    except (PaymentError, gateway.GatewayError) as exc:
        messages.error(request, str(exc) if isinstance(exc, PaymentError)
                       else 'The payment service is unavailable right now. Please try again in a moment.')
        return render(request, 'payments/status.html', {'booking': booking, 'gateway_error': True})

    return render(request, 'payments/checkout.html', {
        'booking': booking, 'payment': payment,
        'razorpay_key': settings.RAZORPAY_KEY_ID,
        'amount_paise': gateway.to_paise(payment.amount),
        'remaining_seconds': max(int((booking.expires_at - timezone.now()).total_seconds()), 0),
    })


@login_required(login_url='/login/')
def payment_success(request, booking_id):
    booking = _own_booking(request, booking_id)
    payment = booking.payments.filter(status__in=[Payment.SUCCESS, Payment.REFUNDED]).first()
    return render(request, 'payments/success.html', {'booking': booking, 'payment': payment})


# --------------------------------------------------------------------------------------
# Calls made by the checkout page (all verified / re-checked on the server)
# --------------------------------------------------------------------------------------

@login_required(login_url='/login/')
@require_POST
def payment_verify(request):
    data = _json_body(request)
    order_id, payment_id = data.get('razorpay_order_id', ''), data.get('razorpay_payment_id', '')
    signature = data.get('razorpay_signature', '')
    payment = get_object_or_404(Payment, razorpay_order_id=order_id, booking__user=request.user)

    if not gateway.verify_payment_signature(order_id, payment_id, signature):
        logger.warning('Invalid payment signature for order %s', order_id)
        return JsonResponse({'ok': False, 'message': 'Payment verification failed.'}, status=400)

    result = confirm_booking_payment(payment.pk, payment_id, signature=signature)
    booking = result.booking
    if result.outcome in (CONFIRMED, 'duplicate'):
        return JsonResponse({'ok': True, 'outcome': result.outcome,
                             'redirect': reverse('payment_success', args=[booking.booking_id])})
    return JsonResponse({
        'ok': False, 'outcome': result.outcome, 'redirect': reverse('checkout', args=[booking.booking_id]),
        'message': 'Your payment was received but the seats are no longer available. A full refund has been started.',
    })


@login_required(login_url='/login/')
@require_POST
def payment_failed(request):
    """The checkout reported a failed attempt; we only act on it after asking Razorpay."""
    data = _json_body(request)
    payment = get_object_or_404(Payment, razorpay_order_id=data.get('razorpay_order_id', ''),
                                booking__user=request.user)
    payment_id = data.get('razorpay_payment_id') or ''
    applied = False
    if payment_id:
        try:
            remote = gateway.fetch_payment(payment_id)
        except gateway.GatewayError:
            remote = None
        if remote and remote.get('order_id') == payment.razorpay_order_id and remote.get('status') == 'failed':
            fail_payment(payment.pk, reason=remote.get('error_description') or data.get('reason', ''),
                         razorpay_payment_id=payment_id)
            applied = True
    return JsonResponse({'ok': True, 'applied': applied,
                         'redirect': reverse('checkout', args=[payment.booking.booking_id])})


@login_required(login_url='/login/')
@require_POST
def payment_cancelled(request):
    """The customer closed the Razorpay window without paying."""
    data = _json_body(request)
    payment = get_object_or_404(Payment, razorpay_order_id=data.get('razorpay_order_id', ''),
                                booking__user=request.user)
    if payment.status == Payment.CREATED:
        fail_payment(payment.pk, reason='Payment cancelled by user', cancelled=True)
    return JsonResponse({'ok': True, 'redirect': reverse('checkout', args=[payment.booking.booking_id])})


@login_required(login_url='/login/')
@require_POST
def payment_retry(request, booking_id):
    """Start over for a failed / cancelled / expired booking: re-reserve the same seats, new order."""
    old = _own_booking(request, booking_id)
    if old.status == Booking.PENDING and old.hold_active:
        return redirect('checkout', booking_id=old.booking_id)
    labels = [label.strip() for label in old.seats_display.split(',') if label.strip()]
    seat_ids = list(Seat.objects.filter(show=old.show, seat_number__in=labels).values_list('id', flat=True))
    try:
        booking = reserve_seats(request.user, old.show, seat_ids)
    except SeatError as exc:
        messages.error(request, f'{exc} Please choose your seats again.')
        return redirect('book_seats', show_id=old.show_id)
    return redirect('checkout', booking_id=booking.booking_id)


@login_required(login_url='/login/')
@require_POST
def booking_cancel(request, booking_id):
    booking = _own_booking(request, booking_id)
    try:
        if booking.status == Booking.PENDING:
            release_booking(booking.pk, Booking.CANCELLED)
            messages.info(request, 'Booking cancelled and seats released.')
        else:
            cancel_confirmed_booking(booking.pk, request.user)
            messages.success(request, 'Booking cancelled. Your refund has been initiated and reaches the original '
                                      'payment method in a few working days.')
    except PaymentError as exc:
        messages.error(request, str(exc))
    return redirect('profile')


# --------------------------------------------------------------------------------------
# Razorpay webhook (the source of truth when the browser never comes back)
# --------------------------------------------------------------------------------------

def _entity(payload, key):
    return (payload.get('payload', {}).get(key, {}) or {}).get('entity', {}) or {}


def _handle_event(payload):
    event = payload.get('event', '')
    if event in ('payment.captured', 'order.paid'):
        entity = _entity(payload, 'payment')
        payment = Payment.objects.filter(razorpay_order_id=entity.get('order_id')).first()
        if payment:
            confirm_booking_payment(payment.pk, entity['id'], method=entity.get('method', ''),
                                    amount_paise=entity.get('amount'))
    elif event == 'payment.failed':
        entity = _entity(payload, 'payment')
        payment = Payment.objects.filter(razorpay_order_id=entity.get('order_id')).first()
        if payment:
            fail_payment(payment.pk, reason=entity.get('error_description', ''), razorpay_payment_id=entity.get('id'))
    elif event in ('refund.processed', 'refund.failed'):
        entity = _entity(payload, 'refund')
        mark_refund(entity.get('id'), entity.get('payment_id'),
                    Refund.PROCESSED if event == 'refund.processed' else Refund.FAILED)


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    raw = request.body
    if not gateway.verify_webhook_signature(raw, request.headers.get('X-Razorpay-Signature', '')):
        return HttpResponse('invalid signature', status=400)
    try:
        payload = json.loads(raw)
    except ValueError:
        return HttpResponse('bad payload', status=400)

    event_id = request.headers.get('X-Razorpay-Event-Id') or payload.get('id') or ''
    if not event_id:
        return HttpResponse('missing event id', status=400)
    event, created = WebhookEvent.objects.get_or_create(
        event_id=event_id, defaults={'event_type': payload.get('event', '')[:60], 'payload': payload})
    if not created and event.processed:
        return HttpResponse('duplicate event ignored')
    try:
        _handle_event(payload)
    except Exception as exc:
        logger.exception('Webhook %s failed', event_id)
        WebhookEvent.objects.filter(pk=event.pk).update(error=str(exc)[:1000])
        return HttpResponse('error', status=500)          # Razorpay will redeliver
    WebhookEvent.objects.filter(pk=event.pk).update(processed=True, error='')
    return HttpResponse('ok')

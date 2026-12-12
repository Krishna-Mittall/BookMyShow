import hashlib
import hmac
import itertools
import json
from datetime import timedelta
from unittest import mock

from django.core import mail
from django.test import TestCase, override_settings
from django.utils import timezone

from bookmyseat.testing import EagerCelery, make_show, make_user
from movies.models import Booking, Seat
from movies.seat_service import reserve_seats
from payments import gateway
from payments.models import Payment, Refund, WebhookEvent
from payments.services import confirm_booking_payment, start_payment

SECRET, WEBHOOK_SECRET = 'key_secret', 'wh_secret'
_orders = itertools.count(1)


def fake_create_order(amount, receipt, notes=None):
    return {'id': f'order_T{next(_orders):05d}', 'currency': 'INR', 'amount': gateway.to_paise(amount)}


def sign(order_id, payment_id):
    return hmac.new(SECRET.encode(), f'{order_id}|{payment_id}'.encode(), hashlib.sha256).hexdigest()


@override_settings(RAZORPAY_KEY_ID='rzp_test_x', RAZORPAY_KEY_SECRET=SECRET, RAZORPAY_WEBHOOK_SECRET=WEBHOOK_SECRET)
class PaymentBase(EagerCelery, TestCase):
    def setUp(self):
        patcher = mock.patch('payments.gateway.create_order', side_effect=fake_create_order)
        self.create_order = patcher.start()
        self.addCleanup(patcher.stop)
        refund_patcher = mock.patch('payments.gateway.refund_payment',
                                    return_value={'id': 'rfnd_1', 'status': 'processed'})
        self.refund = refund_patcher.start()
        self.addCleanup(refund_patcher.stop)

        self.show = make_show(rows=2, seats_per_row=5, price=300)
        self.user = make_user('alice')
        self.client.force_login(self.user)
        self.ids = list(self.show.seats.order_by('id').values_list('id', flat=True))

    def hold(self, count=2, user=None, offset=0):
        return reserve_seats(user or self.user, self.show, self.ids[offset:offset + count])

    def pay_via_callback(self, payment, payment_id='pay_OK1', signature=None):
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/payments/verify/', json.dumps({
                'razorpay_order_id': payment.razorpay_order_id, 'razorpay_payment_id': payment_id,
                'razorpay_signature': signature or sign(payment.razorpay_order_id, payment_id)}),
                content_type='application/json')

    def webhook(self, event, entity_key='payment', entity=None, event_id='evt_1', signature=None):
        body = json.dumps({'event': event, 'payload': {entity_key: {'entity': entity}}})
        sig = signature or hmac.new(WEBHOOK_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        with self.captureOnCommitCallbacks(execute=True):
            return self.client.post('/payments/webhook/razorpay/', body, content_type='application/json',
                                    HTTP_X_RAZORPAY_SIGNATURE=sig, HTTP_X_RAZORPAY_EVENT_ID=event_id)

    def captured(self, payment, payment_id='pay_OK1', amount=None):
        return {'id': payment_id, 'order_id': payment.razorpay_order_id, 'method': 'upi',
                'amount': amount if amount is not None else gateway.to_paise(payment.amount), 'status': 'captured'}


class CheckoutAndVerifyTests(PaymentBase):
    def test_checkout_creates_one_order_and_reuses_it(self):
        booking = self.hold()
        resp = self.client.get(f'/payments/checkout/{booking.booking_id}/')
        self.assertContains(resp, 'order_T')
        self.assertContains(resp, 'checkout.razorpay.com')
        self.client.get(f'/payments/checkout/{booking.booking_id}/')
        self.assertEqual(booking.payments.count(), 1)
        self.assertEqual(self.create_order.call_count, 1)
        self.assertEqual(booking.payments.get().amount, 600)

    def test_other_users_cannot_open_my_checkout(self):
        booking = self.hold()
        self.client.force_login(make_user('mallory'))
        self.assertEqual(self.client.get(f'/payments/checkout/{booking.booking_id}/').status_code, 404)

    def test_successful_callback_confirms_booking_records_payment_and_emails_ticket(self):
        booking = self.hold()
        payment = start_payment(booking)
        resp = self.pay_via_callback(payment)
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()['ok'])
        booking.refresh_from_db(); payment.refresh_from_db()
        self.assertEqual(booking.status, Booking.CONFIRMED)
        self.assertIsNotNone(booking.confirmed_at)
        self.assertEqual((payment.status, payment.transaction_id, payment.razorpay_payment_id),
                         (Payment.SUCCESS, 'pay_OK1', 'pay_OK1'))
        self.assertEqual(Seat.objects.filter(booking=booking, status=Seat.BOOKED).count(), 2)
        # ticket e-mail (background task, run inline here) with the PDF attached
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['alice@example.com'])
        self.assertEqual(mail.outbox[0].attachments[0][2], 'application/pdf')
        self.assertTrue(mail.outbox[0].attachments[0][1].startswith(b'%PDF'))
        booking.refresh_from_db()
        self.assertEqual(booking.ticket_email_status, Booking.EMAIL_SENT)

    def test_invalid_signature_is_rejected_and_booking_stays_unconfirmed(self):
        booking = self.hold()
        payment = start_payment(booking)
        resp = self.pay_via_callback(payment, signature='deadbeef')
        self.assertEqual(resp.status_code, 400)
        booking.refresh_from_db(); payment.refresh_from_db()
        self.assertEqual((booking.status, payment.status), (Booking.PENDING, Payment.CREATED))
        self.assertEqual(len(mail.outbox), 0)

    def test_duplicate_confirmations_create_exactly_one_booking_and_one_email(self):
        booking = self.hold()
        payment = start_payment(booking)
        self.pay_via_callback(payment)                                   # browser callback
        self.pay_via_callback(payment)                                   # user double-click / replay
        self.webhook('payment.captured', entity=self.captured(payment), event_id='evt_a')   # webhook
        self.webhook('payment.captured', entity=self.captured(payment), event_id='evt_b')   # second delivery id
        self.assertEqual(Booking.objects.count(), 1)
        self.assertEqual(Payment.objects.filter(status=Payment.SUCCESS).count(), 1)
        self.assertEqual(Seat.objects.filter(status=Seat.BOOKED).count(), 2)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(Refund.objects.count(), 0)

    def test_confirm_function_is_idempotent_directly(self):
        booking = self.hold()
        payment = start_payment(booking)
        first = confirm_booking_payment(payment.pk, 'pay_X')
        second = confirm_booking_payment(payment.pk, 'pay_X')
        self.assertEqual((first.outcome, second.outcome), ('confirmed', 'duplicate'))

    def test_two_orders_paid_for_same_booking_second_is_refunded(self):
        booking = self.hold()
        first = start_payment(booking)
        Payment.objects.filter(pk=first.pk).update(status=Payment.FAILED)    # pretend a retry created order 2
        second = start_payment(booking)
        Payment.objects.filter(pk=first.pk).update(status=Payment.CREATED)
        self.assertEqual(confirm_booking_payment(first.pk, 'pay_1').outcome, 'confirmed')
        self.assertEqual(confirm_booking_payment(second.pk, 'pay_2').outcome, 'refunding')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.CONFIRMED)
        self.refund.assert_called_once()
        self.assertEqual(Refund.objects.get().status, Refund.PROCESSED)
        self.assertEqual(Payment.objects.get(pk=second.pk).status, Payment.REFUNDED)


class WebhookTests(PaymentBase):
    def test_bad_signature_rejected(self):
        resp = self.webhook('payment.captured', entity={'id': 'p', 'order_id': 'o'}, signature='nope')
        self.assertEqual(resp.status_code, 400)
        self.assertEqual(WebhookEvent.objects.count(), 0)

    def test_captured_event_confirms_even_if_browser_never_returns(self):
        booking = self.hold()
        payment = start_payment(booking)
        resp = self.webhook('payment.captured', entity=self.captured(payment))
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.CONFIRMED)
        self.assertTrue(WebhookEvent.objects.get(event_id='evt_1').processed)

    def test_same_event_delivered_twice_is_ignored(self):
        booking = self.hold()
        payment = start_payment(booking)
        self.webhook('payment.captured', entity=self.captured(payment))
        resp = self.webhook('payment.captured', entity=self.captured(payment))
        self.assertContains(resp, 'duplicate')
        self.assertEqual(WebhookEvent.objects.count(), 1)

    def test_amount_mismatch_is_ignored(self):
        booking = self.hold()
        payment = start_payment(booking)
        self.webhook('payment.captured', entity=self.captured(payment, amount=100))
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.PENDING)
        self.assertEqual(Payment.objects.get(pk=payment.pk).status, Payment.CREATED)

    def test_failed_event_releases_seats(self):
        booking = self.hold()
        payment = start_payment(booking)
        entity = {'id': 'pay_F1', 'order_id': payment.razorpay_order_id, 'error_description': 'Card declined'}
        self.webhook('payment.failed', entity=entity)
        booking.refresh_from_db(); payment.refresh_from_db()
        self.assertEqual((booking.status, payment.status), (Booking.FAILED, Payment.FAILED))
        self.assertEqual(payment.failure_reason, 'Card declined')
        self.assertEqual(payment.transaction_id, 'pay_F1')
        self.assertEqual(self.show.seats.filter(status=Seat.AVAILABLE).count(), 10)

    def test_unknown_order_is_acknowledged_and_ignored(self):
        resp = self.webhook('payment.captured', entity={'id': 'pay_9', 'order_id': 'order_other', 'amount': 1})
        self.assertEqual(resp.status_code, 200)

    def test_refund_processed_event(self):
        booking = self.hold()
        payment = start_payment(booking)
        confirm_booking_payment(payment.pk, 'pay_R')
        self.refund.return_value = {'id': 'rfnd_77', 'status': 'pending'}
        from payments.services import cancel_confirmed_booking
        cancel_confirmed_booking(booking.pk, self.user)
        self.assertEqual(Refund.objects.get().status, Refund.PENDING)
        self.webhook('refund.processed', entity_key='refund', entity={'id': 'rfnd_77', 'payment_id': 'pay_R'})
        self.assertEqual(Refund.objects.get().status, Refund.PROCESSED)
        self.assertEqual(Payment.objects.get(pk=payment.pk).status, Payment.REFUNDED)


class FailureCancelRetryTests(PaymentBase):
    def test_cancelled_payment_is_recorded_and_seats_released(self):
        booking = self.hold()
        payment = start_payment(booking)
        resp = self.client.post('/payments/cancelled/', json.dumps({'razorpay_order_id': payment.razorpay_order_id}),
                                content_type='application/json')
        self.assertEqual(resp.status_code, 200)
        booking.refresh_from_db(); payment.refresh_from_db()
        self.assertEqual((booking.status, payment.status), (Booking.CANCELLED, Payment.CANCELLED))
        self.assertEqual(self.show.seats.filter(status=Seat.AVAILABLE).count(), 10)

    def test_client_reported_failure_needs_razorpay_confirmation(self):
        booking = self.hold()
        payment = start_payment(booking)
        body = json.dumps({'razorpay_order_id': payment.razorpay_order_id, 'razorpay_payment_id': 'pay_F'})
        with mock.patch('payments.gateway.fetch_payment',
                        return_value={'order_id': payment.razorpay_order_id, 'status': 'captured'}):
            self.client.post('/payments/failed/', body, content_type='application/json')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.PENDING)      # lie ignored
        with mock.patch('payments.gateway.fetch_payment',
                        return_value={'order_id': payment.razorpay_order_id, 'status': 'failed',
                                      'error_description': 'Insufficient funds'}):
            self.client.post('/payments/failed/', body, content_type='application/json')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.FAILED)

    def test_retry_after_failure_reserves_same_seats_with_new_order(self):
        booking = self.hold()
        payment = start_payment(booking)
        from payments.services import fail_payment
        fail_payment(payment.pk, 'declined')
        resp = self.client.post(f'/payments/retry/{booking.booking_id}/')
        new = Booking.objects.exclude(pk=booking.pk).get()
        self.assertRedirects(resp, f'/payments/checkout/{new.booking_id}/', fetch_redirect_response=False)
        self.assertEqual(new.seats_display, booking.seats_display)
        self.assertEqual(new.status, Booking.PENDING)
        new_payment = start_payment(new)
        self.assertNotEqual(new_payment.razorpay_order_id, payment.razorpay_order_id)
        self.assertEqual(self.pay_via_callback(new_payment, 'pay_RETRY').json()['ok'], True)
        self.assertEqual(Booking.objects.get(pk=new.pk).status, Booking.CONFIRMED)

    def test_retry_when_seats_gone_goes_back_to_seat_map(self):
        booking = self.hold()
        payment = start_payment(booking)
        from payments.services import fail_payment
        fail_payment(payment.pk, 'declined')
        reserve_seats(make_user('bob'), self.show, self.ids[:1])
        resp = self.client.post(f'/payments/retry/{booking.booking_id}/')
        self.assertRedirects(resp, f'/movies/theater/{self.show.id}/seats/book/', fetch_redirect_response=False)

    def test_late_success_after_failure_reclaims_free_seats(self):
        booking = self.hold()
        payment = start_payment(booking)
        from payments.services import fail_payment
        fail_payment(payment.pk, 'declined first try')       # seats released ...
        result = confirm_booking_payment(payment.pk, 'pay_LATE')   # ... but the retry inside Razorpay succeeded
        self.assertEqual(result.outcome, 'confirmed')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.CONFIRMED)
        self.assertEqual(Seat.objects.filter(booking=booking, status=Seat.BOOKED).count(), 2)

    def test_late_success_when_seats_were_taken_is_refunded_not_double_booked(self):
        booking = self.hold()
        payment = start_payment(booking)
        from payments.services import fail_payment
        fail_payment(payment.pk, 'declined')
        other = reserve_seats(make_user('bob'), self.show, self.ids[:2])     # somebody grabs them
        result = confirm_booking_payment(payment.pk, 'pay_LATE')
        self.assertEqual(result.outcome, 'refunding')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.FAILED)
        self.assertEqual(Seat.objects.filter(booking=other).count(), 2)       # bob keeps his seats
        self.refund.assert_called_once()
        self.assertEqual(Payment.objects.get(pk=payment.pk).status, Payment.REFUNDED)


class CancelConfirmedBookingTests(PaymentBase):
    def confirmed(self):
        booking = self.hold()
        confirm_booking_payment(start_payment(booking).pk, 'pay_C')
        return Booking.objects.get(pk=booking.pk)

    def test_cancel_frees_seats_and_refunds(self):
        booking = self.confirmed()
        resp = self.client.post(f'/payments/cancel-booking/{booking.booking_id}/', follow=True)
        booking.refresh_from_db()
        self.assertEqual(booking.status, Booking.CANCELLED)
        self.assertIsNotNone(booking.cancelled_at)
        self.assertEqual(self.show.seats.filter(status=Seat.AVAILABLE).count(), 10)
        self.refund.assert_called_once()
        refund = Refund.objects.get()
        self.assertEqual((refund.amount, refund.status), (600, Refund.PROCESSED))
        self.assertContains(resp, 'refund has been initiated')

    def test_cannot_cancel_inside_cutoff_window(self):
        booking = self.confirmed()
        type(booking).objects.filter(pk=booking.pk).update()
        self.show.start_time = timezone.now() + timedelta(minutes=30)
        self.show.save(generate_seats=False)
        resp = self.client.post(f'/payments/cancel-booking/{booking.booking_id}/', follow=True)
        self.assertContains(resp, 'can no longer be cancelled')
        self.assertEqual(Booking.objects.get(pk=booking.pk).status, Booking.CONFIRMED)
        self.refund.assert_not_called()

    def test_cannot_cancel_someone_elses_booking(self):
        booking = self.confirmed()
        self.client.force_login(make_user('mallory'))
        self.assertEqual(self.client.post(f'/payments/cancel-booking/{booking.booking_id}/').status_code, 404)


class GatewayUnitTests(TestCase):
    @override_settings(RAZORPAY_KEY_SECRET=SECRET, RAZORPAY_WEBHOOK_SECRET=WEBHOOK_SECRET)
    def test_signatures(self):
        self.assertTrue(gateway.verify_payment_signature('o1', 'p1', sign('o1', 'p1')))
        self.assertFalse(gateway.verify_payment_signature('o1', 'p2', sign('o1', 'p1')))
        self.assertFalse(gateway.verify_payment_signature('o1', 'p1', ''))
        body = b'{"a":1}'
        good = hmac.new(WEBHOOK_SECRET.encode(), body, hashlib.sha256).hexdigest()
        self.assertTrue(gateway.verify_webhook_signature(body, good))
        self.assertFalse(gateway.verify_webhook_signature(body + b' ', good))

    def test_to_paise(self):
        self.assertEqual(gateway.to_paise('599.50'), 59950)
        self.assertEqual(gateway.to_paise(300), 30000)


class TransactionIdTests(PaymentBase):
    def test_every_payment_gets_a_transaction_id(self):
        booking = self.hold()
        payment = Payment.objects.create(booking=booking, razorpay_order_id='order_x1', amount=booking.total_amount)
        self.assertEqual(payment.transaction_id, 'order_x1')
        payment.status = Payment.FAILED
        payment.transaction_id = ''
        payment.save(update_fields=['status'])
        payment.refresh_from_db()
        self.assertEqual(payment.transaction_id, 'order_x1')
